/* Partie propre au RP2350 du firmware de test gdbtrace : horloge, cœur 1, tampon de trace.
 *
 * La démo FreeRTOS (../freertos/main.c) tourne sur le cœur 0. Le cœur 1 tourne hors de tout
 * RTOS : core1_step en boucle, qui recopie le nombre d'entrées du journal des tâches écrit par
 * le cœur 0 (une donnée partagée entre les deux cœurs, comme dans ../multicore-an521). Il part
 * d'un constructeur, avant main : la démo commune n'a pas à le connaître.
 *
 * Les GPIO 1 à 5 restent libres : c'est le port de trace parallèle du RP2350 (fonction 9,
 * TRACECLK puis TRACEDATA0-3), que GdbTrace programme. */
#include <stdint.h>

#include "pico/multicore.h"
#include "hardware/clocks.h"

#include "FreeRTOSConfig.h"
#include "../common/gdbtrace_task_log.h"

volatile uint32_t core1_count;
volatile uint32_t core1_seen;           /* dernière valeur lue du cœur 0 */
volatile uint32_t core1_started;

void __attribute__((noinline)) core1_step(void)
{
    core1_count++;
    core1_seen = gdbtrace_task_log.head;
}

static void core1_main(void)
{
    core1_started = 1;
    for (;;)
        core1_step();
}

__attribute__((constructor)) static void board_init(void)
{
    if (GDBTRACE_CLK_KHZ != 150000)
        set_sys_clock_khz(GDBTRACE_CLK_KHZ, true);
    multicore_launch_core1(core1_main);
}

/* Tampon de trace : la capture de trace du RP2350 (FIFO de CORESIGHT_TRACE, 0x50700000, qui
 * échantillonne la sortie du TPIU) n'a pas d'autre destination que la mémoire, par DMA (DREQ
 * 53). GdbTrace trouve ce tampon par son symbole, y fait écrire un canal DMA en anneau et le lit
 * à chaque arrêt, comme l'ETR de la N6. 32 Ko : la plus grande fenêtre d'adresse que fait
 * tourner le DMA du RP2350 (CTRL.RING_SIZE = 15), alignée sur sa taille. Hors de l'image, jamais
 * remis à zéro. */
__attribute__((section(".uninitialized_data.trace"), aligned(32768), used))
unsigned char __trace_buffer__[32 * 1024];

/* Une faute reste là, sans BKPT (celui du Pico SDK arrête le cœur sans débogueur). */
void isr_hardfault(void)
{
    for (;;) {}
}

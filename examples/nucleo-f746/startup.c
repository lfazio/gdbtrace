/* Démarrage du firmware de test gdbtrace sur Nucleo-F746ZG : table des vecteurs système (aucune
 * interruption de périphérique n'est utilisée), FPU activée (port FreeRTOS ARM_CM7 r0p1,
 * flottants matériels), .data copiée, .bss mise à zéro, caches I et D activés.
 *
 * Données et pile en DTCM (0x20000000, jamais en cache) : la sonde lit en marche ce que le
 * cœur écrit (RTT, journal des tâches, RTOS). `cache_probe`, en SRAM1 (écriture différée), est
 * réécrite à chaque tick : la ligne du test de cohérence de la sonde (gdbtrace_cache.c). */
#include <stdint.h>

#include "../common/gdbtrace_cache.h"

extern uint32_t _estack, _etext, _sdata, _edata, _sbss, _ebss;
int main(void);

void vPortSVCHandler(void);
void xPortPendSVHandler(void);
void xPortSysTickHandler(void);

void Default_Handler(void) { for (;;) {} }
void HardFault_Handler(void) { for (;;) {} }

#define SCB_CPACR (*(volatile uint32_t *)0xE000ED88u)

void Reset_Handler(void)
{
    SCB_CPACR |= 0xFu << 20;                 /* CP10, CP11 : accès complet à la FPU */
    __asm volatile ("dsb\n isb");
    uint32_t *src = &_etext, *dst = &_sdata;
    while (dst < &_edata) *dst++ = *src++;
    for (dst = &_sbss; dst < &_ebss; ) *dst++ = 0;
    gdbtrace_cache_enable();
    main();
    for (;;) {}
}

void vApplicationTickHook(void)
{
    gdbtrace_cache_probe_tick();
}

__attribute__((section(".isr_vector"), used))
const void *vector_table[16] = {
    &_estack, Reset_Handler, Default_Handler, HardFault_Handler,
    Default_Handler, Default_Handler, Default_Handler, 0, 0, 0, 0,
    vPortSVCHandler, Default_Handler, 0, xPortPendSVHandler, xPortSysTickHandler,
};

/* Caches L1 d'un Cortex-M7 / M55, activés au démarrage par les firmwares de test des cartes
 * F746 et N6 (comme SCB_EnableICache / SCB_EnableDCache de CMSIS) : I-cache invalidé puis
 * activé ; D-cache invalidé par set/voie puis activé.
 *
 * `cache_probe` : une ligne de 32 octets dans une zone en écriture différée (section
 * .cache_probe, placée par le script d'édition des liens), réécrite à chaque tick
 * (gdbtrace_cache_probe_tick) : la ligne est presque toujours sale dans le D-cache, et la
 * mémoire, que lit la sonde, en retard. GdbTrace nettoie le D-cache à chaque arrêt pour lire
 * ce que voit le cœur ; tests/boards.py (cache_passes) le vérifie. */
#include "gdbtrace_cache.h"

#define SCB_CCR     (*(volatile uint32_t *)0xE000ED14u)
#define SCB_CCSIDR  (*(volatile uint32_t *)0xE000ED80u)
#define SCB_CSSELR  (*(volatile uint32_t *)0xE000ED84u)
#define SCB_ICIALLU (*(volatile uint32_t *)0xE000EF50u)
#define SCB_DCISW   (*(volatile uint32_t *)0xE000EF60u)
#define CCR_DC      (1u << 16)
#define CCR_IC      (1u << 17)

volatile uint32_t cache_probe[8] __attribute__((aligned(32), section(".cache_probe")));
static uint32_t probe_count;

void gdbtrace_cache_enable(void)
{
    __asm volatile ("dsb\n isb" ::: "memory");
    SCB_ICIALLU = 0u;
    __asm volatile ("dsb\n isb" ::: "memory");
    SCB_CCR |= CCR_IC;
    __asm volatile ("dsb\n isb" ::: "memory");

    SCB_CSSELR = 0u;                              /* D-cache de niveau 1 */
    __asm volatile ("dsb" ::: "memory");
    uint32_t ccsidr = SCB_CCSIDR;
    uint32_t sets = ((ccsidr >> 13) & 0x7FFFu) + 1u;
    uint32_t ways = ((ccsidr >> 3) & 0x3FFu) + 1u;
    /* voie dans les bits de poids fort (4 voies : bits 31:30), set à partir du bit 5 (lignes de
     * 32 octets) */
    uint32_t way_shift = ways == 1u ? 32u : (uint32_t)__builtin_clz(ways - 1u);
    for (uint32_t w = 0; w < ways; w++) {
        for (uint32_t s = 0; s < sets; s++) {
            SCB_DCISW = (way_shift < 32u ? (w << way_shift) : 0u) | (s << 5);
        }
    }
    __asm volatile ("dsb" ::: "memory");
    SCB_CCR |= CCR_DC;
    __asm volatile ("dsb\n isb" ::: "memory");

    for (unsigned i = 0; i < 8u; i++) {
        cache_probe[i] = 0u;                       /* ligne allouée (écriture différée), sale */
    }
}

void gdbtrace_cache_probe_tick(void)
{
    probe_count++;
    cache_probe[0] = (GDBTRACE_CACHE_PROBE_MAGIC << 16) | (probe_count & 0xFFFFu);
}

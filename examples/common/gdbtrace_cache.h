/* Caches L1 d'un Cortex-M7 / M55 (firmwares de test des cartes F746 et N6) : voir
 * gdbtrace_cache.c. */
#ifndef GDBTRACE_CACHE_H
#define GDBTRACE_CACHE_H

#include <stdint.h>

#define GDBTRACE_CACHE_PROBE_MAGIC 0xCAC0u        /* poids fort de cache_probe[0] */

extern volatile uint32_t cache_probe[8];

void gdbtrace_cache_enable(void);
void gdbtrace_cache_probe_tick(void);

#endif

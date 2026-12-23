/* Code ARMv8.1-M pour la trace : boucles à faible coût (WLS / DLS / LE), Helium (MVE) et
 * « branch future » (BF, BFCSEL, BFX, BFL), compilées en -O2 quel que soit le reste du firmware
 * (-O0). Appelées à chaque tick de FreeRTOS (vApplicationTickHook, dans l'interruption
 * SysTick) : la trace ETM du M55 en contient donc toujours, et le décodeur doit savoir que LE
 * est un branchement, et suivre les BF* comme le dit TRCIDR0.BF (0 sur ce M55 : instructions
 * ordinaires, le cœur exécute le branchement de repli du point de branchement). */
#include <stdint.h>

#include "../common/gdbtrace_cache.h"

#define N_SAMPLES 64

volatile uint32_t lob_sum, lob_ticks, lob_bf_result, lob_bf_tick;
int32_t lob_samples[N_SAMPLES];

/* Boucle à compteur : le compilateur en fait une boucle WLS / LE (ou DLS / LE). */
__attribute__((optimize("O2"), noinline)) uint32_t lob_count(const int32_t *v, uint32_t n)
{
    uint32_t acc = 0;
    for (uint32_t i = 0; i < n; i++) {
        acc += (uint32_t)v[i] ^ i;
    }
    return acc;
}

/* Boucle vectorisée : Helium avec prédication de queue (DLSTP / LETP). */
__attribute__((optimize("O3"), noinline)) void lob_scale(int32_t *v, uint32_t n, int32_t k)
{
    for (uint32_t i = 0; i < n; i++) {
        v[i] = v[i] * k + (int32_t)i;
    }
}

/* Branch future écrites à la main (GCC n'en émet pas) : chaque point de branchement porte le
 * branchement de repli de même effet, exécuté si le cœur ignore le BF ; le flag Z de BFCSEL
 * n'est pas touché avant son point de branchement (add.w sans S). Les deux « add #64 » ne
 * s'exécutent jamais. Rend 59 si t est pair (BFCSEL pris), 63 sinon. */
__attribute__((naked, noinline)) uint32_t lob_branch_future(uint32_t t)
{
    (void)t;
    __asm volatile(
        "    push    {r4, lr}\n"
        "    movs    r1, #0\n"
        "    bf      1f, 2f\n"                 /* au point 1 : branche vers 2 */
        "    add.w   r1, r1, #1\n"
        "1:  b.w     2f\n"                     /* repli */
        "    add.w   r1, r1, #64\n"            /* jamais exécutée */
        "2:  lsls    r2, r0, #31\n"            /* Z : t pair */
        "    bfcsel  3f, 5f, 4f, eq\n"         /* pair : vers 5 ; impair : 4, après le repli */
        "    add.w   r1, r1, #2\n"
        "3:  beq.n   5f\n"                     /* repli de 16 bits */
        "4:  add.w   r1, r1, #4\n"             /* t impair seulement */
        "5:  adr.w   r3, 6f\n"
        "    orr     r3, r3, #1\n"
        "    bfx     7f, r3\n"                 /* au point 7 : branche vers r3 */
        "    add.w   r1, r1, #8\n"
        "7:  bx      r3\n"                     /* repli */
        "    add.w   r1, r1, #64\n"            /* jamais exécutée */
        "6:  bfl     8f, 9f\n"                 /* au point 8 : appel de 9 */
        "    add.w   r1, r1, #16\n"
        "8:  bl      9f\n"                     /* repli */
        "    mov     r0, r1\n"
        "    pop     {r4, pc}\n"
        "9:  add.w   r1, r1, #32\n"
        "    bx      lr\n");
}

void vApplicationTickHook(void)
{
    uint32_t t = ++lob_ticks;
    lob_scale(lob_samples, 8u + (t & 31u), 3);
    lob_sum = lob_count(lob_samples, 1u + (t % N_SAMPLES));
    lob_bf_result = lob_branch_future(t);
    lob_bf_tick = t;                             /* le tick de ce résultat */
    gdbtrace_cache_probe_tick();                 /* ligne de test du cache (écriture différée) */
}

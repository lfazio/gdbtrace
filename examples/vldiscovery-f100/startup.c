/* Démarrage du firmware de test gdbtrace sur STM32VLDISCOVERY (STM32F100RB, Cortex-M3) : table
 * des vecteurs système, .data copiée, .bss mise à zéro. Horloge du reset : HSI, 8 MHz. */
#include <stdint.h>

extern uint32_t _estack, _etext, _sdata, _edata, _sbss, _ebss;
int main(void);

void vPortSVCHandler(void);
void xPortPendSVHandler(void);
void xPortSysTickHandler(void);

/* Chacun dans son mot : deux breakpoints matériels dans un même mot (l'un sur chaque moitié)
 * n'arrêtent pas ce Cortex-M3 (r1p1, FPB v1) sur la seconde, mesuré. */
#define SPIN __attribute__((aligned(4))) void
SPIN Default_Handler(void) { for (;;) {} }
SPIN HardFault_Handler(void) { for (;;) {} }

void Reset_Handler(void)
{
    uint32_t *src = &_etext, *dst = &_sdata;
    while (dst < &_edata) *dst++ = *src++;
    for (dst = &_sbss; dst < &_ebss; ) *dst++ = 0;
    main();
    for (;;) {}
}

__attribute__((section(".isr_vector"), used))
const void *vector_table[16] = {
    &_estack, Reset_Handler, Default_Handler, HardFault_Handler,
    Default_Handler, Default_Handler, Default_Handler, 0, 0, 0, 0,
    vPortSVCHandler, Default_Handler, 0, xPortPendSVHandler, xPortSysTickHandler,
};

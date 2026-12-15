#include <stdint.h>

extern uint32_t _estack, _etext, _sdata, _edata, _sbss, _ebss;
int main(void);

/* Gestionnaires du port ThreadX cortex_m3 (PendSV) et de la démo (SysTick, main.c) */
void __tx_PendSVHandler(void);
void SysTick_Handler(void);

void Default_Handler(void) { for (;;) {} }
void HardFault_Handler(void) { for (;;) {} }

void Reset_Handler(void)
{
#ifdef __ARM_FP
    /* FPU ouverte (CPACR : CP10 et CP11 en accès complet) avant tout code flottant */
    *(volatile uint32_t *)0xE000ED88u |= 0xFu << 20;
    __asm__ volatile("dsb\n isb");
#endif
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
    Default_Handler, Default_Handler, 0, __tx_PendSVHandler, SysTick_Handler,
};

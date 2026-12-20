/* Démarrage de la démo des fautes : un gestionnaire distinct par faute, pour que la vue Faute
 * montre lequel a été pris. */
#include <stdint.h>

extern uint32_t _estack, _etext, _sdata, _edata, _sbss, _ebss;
extern const void *vector_table[];
int main(void);

void Default_Handler(void) { for (;;) {} }
void HardFault_Handler(void) { for (;;) {} }
void MemManage_Handler(void) { for (;;) {} }
void BusFault_Handler(void) { for (;;) {} }
void UsageFault_Handler(void) { for (;;) {} }

#if defined(IMAGE_IN_RAM)
/* STM32N6 : image entière en RAM, chargée par le débogueur. La ROM de démarrage laisse sa table
 * des vecteurs et peut-être une limite de pile au-dessus de la nôtre. */
void reset_c(void)
{
    *(volatile uint32_t *)0xE000ED08u = (uint32_t)vector_table;      /* VTOR */
    __asm volatile ("dsb\n isb");
    for (uint32_t *dst = &_sbss; dst < &_ebss; ) *dst++ = 0;
    main();
    for (;;) {}
}

__attribute__((naked)) void Reset_Handler(void)
{
    __asm volatile (
        "movs r0, #0\n"
        "msr msplim, r0\n"
        "msr psplim, r0\n"
        "ldr r0, =_estack\n"
        "msr msp, r0\n"
        "isb\n"
        "b reset_c\n");
}
#else
void Reset_Handler(void)
{
    uint32_t *src = &_etext, *dst = &_sdata;
    while (dst < &_edata) *dst++ = *src++;
    for (dst = &_sbss; dst < &_ebss; ) *dst++ = 0;
    main();
    for (;;) {}
}
#endif

__attribute__((section(".isr_vector"), used))
const void *vector_table[16] = {
    &_estack, Reset_Handler, Default_Handler, HardFault_Handler,
    MemManage_Handler, BusFault_Handler, UsageFault_Handler, 0, 0, 0, 0,
    Default_Handler, Default_Handler, 0, Default_Handler, Default_Handler,
};

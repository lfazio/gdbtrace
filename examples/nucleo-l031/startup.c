/* Démarrage du firmware de test gdbtrace sur Nucleo-L031K6 : table des vecteurs système (le
 * M0+ n'en a pas d'autre qui serve), .data copiée, .bss mise à zéro. Gestionnaires du port
 * FreeRTOS ARM_CM0 (V11.3). */
#include <stdint.h>

extern uint32_t _estack, _etext, _sdata, _edata, _sbss, _ebss;
int main(void);

void SVC_Handler(void);
void PendSV_Handler(void);
void SysTick_Handler(void);

void Default_Handler(void) { for (;;) {} }
void HardFault_Handler(void) { for (;;) {} }

#define RCC_CR    (*(volatile uint32_t *)0x40021000u)
#define RCC_CFGR  (*(volatile uint32_t *)0x4002100Cu)

void Reset_Handler(void)
{
    /* Au reset, un STM32L0 est sur le MSI à 2,1 MHz : passage au HSI16. Tension 2 au reset :
     * 16 MHz demande 1 état d'attente (RM0377, 3.3.3). */
    *(volatile uint32_t *)0x40022000u |= 1u; /* FLASH_ACR.LATENCY */
    RCC_CR |= 1u;                            /* HSI16ON */
    while (!(RCC_CR & 4u)) {}                /* HSI16RDYF */
    RCC_CFGR = (RCC_CFGR & ~3u) | 1u;        /* SW = HSI16 */
    while ((RCC_CFGR & 0xCu) != 0x4u) {}     /* SWS */
    uint32_t *src = &_etext, *dst = &_sdata;
    while (dst < &_edata) *dst++ = *src++;
    for (dst = &_sbss; dst < &_ebss; ) *dst++ = 0;
    main();
    for (;;) {}
}

__attribute__((section(".isr_vector"), used))
const void *vector_table[16] = {
    &_estack, Reset_Handler, Default_Handler, HardFault_Handler,
    0, 0, 0, 0, 0, 0, 0,
    SVC_Handler, 0, 0, PendSV_Handler, SysTick_Handler,
};

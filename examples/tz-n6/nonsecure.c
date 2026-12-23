/* Démo TrustZone sur Nucleo-N657X0-Q, monde non sécurisé (moitié basse de l'AXISRAM2,
 * alias 0x24100000) : nonsecure.elf, lié à la bibliothèque d'import de l'image sécurisée ;
 * ses octets sont dans tz-n6.elf, ses symboles par --add-symbols.
 *
 * À chaque tour, `ns_step` appelle le monde sécurisé par le veneer de `secure_add` (SG) ; tous
 * les 8 tours, `secure_visit` rappelle `ns_callback` (pile NS → S → NS).
 * `ns_fault_kind` (écrit par le débogueur, après l'arrivée dans ns_main) :
 *   1 : appel d'une adresse sécurisée qui n'est pas une entrée → SecureFault INVEP ;
 *   2 : lecture de la mémoire sécurisée → SecureFault AUVIOL, adresse dans SFAR.
 * Aucune fonction de la bibliothèque (libgcc serait liée côté sécurisé : INVEP). */
#include <stdint.h>

extern uint32_t _ns_estack, _ns_sbss, _ns_ebss;

int secure_add(int a, int b);                    /* veneers : bibliothèque d'import secure_nsc.o */
void secure_visit(void (*callback)(void));

#define SECURE_CODE 0x34180400u                  /* début de l'image sécurisée */

volatile uint32_t ns_loops;
volatile int ns_result;
volatile uint32_t ns_callbacks;
volatile uint32_t ns_fault_kind;
volatile uint32_t ns_seen;

void __attribute__((noinline)) ns_callback(void)
{
    ns_callbacks++;
}

static void __attribute__((noinline)) ns_step(void)
{
    ns_loops++;
    ns_result = secure_add((int)ns_loops, 1);
    if ((ns_loops & 7u) == 0u)
        secure_visit(ns_callback);
}

volatile int ns_indirect;
int (*volatile ns_add)(int, int);                /* fonction d'entrée appelée par pointeur (blx) */

int ns_main(void)
{
    ns_add = secure_add;
    for (;;) {
        ns_step();
        ns_indirect = ns_add((int)ns_loops, 2);
        if (ns_fault_kind == 1u) {
            ns_fault_kind = 0u;
            ((void (*)(void))(SECURE_CODE | 1u))();      /* pas une entrée NSC : INVEP */
        } else if (ns_fault_kind == 2u) {
            ns_fault_kind = 0u;
            ns_seen = *(volatile uint32_t *)SECURE_CODE; /* mémoire sécurisée : AUVIOL */
        }
    }
}

void NS_Default_Handler(void) { for (;;) {} }
void NS_HardFault_Handler(void) { for (;;) {} }

void NS_Reset_Handler(void)
{
    for (uint32_t *dst = &_ns_sbss; dst < &_ns_ebss; ) *dst++ = 0;
    ns_main();
    for (;;) {}
}

__attribute__((section(".isr_vector"), used))
const uint32_t ns_vector_table[16] = {
    (uint32_t)&_ns_estack, (uint32_t)NS_Reset_Handler, (uint32_t)NS_Default_Handler,
    (uint32_t)NS_HardFault_Handler, (uint32_t)NS_Default_Handler, (uint32_t)NS_Default_Handler,
    (uint32_t)NS_Default_Handler, 0, 0, 0, 0, (uint32_t)NS_Default_Handler,
    (uint32_t)NS_Default_Handler, 0, (uint32_t)NS_Default_Handler, (uint32_t)NS_Default_Handler,
};

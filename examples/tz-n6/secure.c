/* Démo TrustZone sur Nucleo-N657X0-Q (STM32N657, Cortex-M55), monde sécurisé.
 *
 * tz-n6.elf, chargé en AXISRAM2 par le débogueur (GdbTrace : --ram-boot --program) : le monde
 * sécurisé à 0x34180400 (alias sécurisé, moitié haute), les veneers NSC à 0x341FF000, et les
 * octets de nonsecure.elf à 0x24100000 (alias non sécurisé, moitié basse ; ses symboles :
 * --add-symbols examples/tz-n6/nonsecure.elf).
 *
 * Au reset tout est sécurisé : SAU sans région, pare-feux des mémoires (RISAF) dans leur état de
 * reset (accès sécurisés, privilégiés, CID 1). main :
 * - RISAF3, pare-feu de l'AXISRAM2 : la moitié basse devient non sécurisée. Seuls les accès non
 *   sécurisés y passent alors : une lecture sécurisée rend 0, une écriture est ignorée, sans
 *   faute (seul un fetch fait une erreur de bus, RM0486 §3.5.3) ;
 * - SAU : toutes ses régions coupées (la ROM de démarrage en laisse), puis région 0 NSC sur
 *   les veneers, région 1 NS sur la moitié basse, région 2 NS sur les périphériques (alias
 *   0x4xxxxxxx), le reste sécurisé ;
 * - VTOR_NS et MSP_NS pris dans la table des vecteurs NS, puis le monde non sécurisé démarre
 *   (BLXNS).
 *
 * Le monde NS appelle `secure_add` par son veneer (SG) à chaque tour, et tous les 8 tours
 * `secure_visit`, qui rappelle une fonction non sécurisée (BLXNS) : pile NS → S → NS.
 * Flottants : aucun (-mfloat-abi=soft), ni FPU ni MVE à ouvrir au monde NS. */
#include <arm_cmse.h>
#include <stdint.h>

extern uint32_t _estack, _sbss, _ebss;
extern uint32_t _sg_start[], _sg_end[];
extern const void *vector_table[];

#define SCB_VTOR     (*(volatile uint32_t *)0xE000ED08u)
#define SCB_SHCSR    (*(volatile uint32_t *)0xE000ED24u)
#define SCB_NS_VTOR  (*(volatile uint32_t *)0xE002ED08u)
#define SAU_CTRL     (*(volatile uint32_t *)0xE000EDD0u)
#define SAU_TYPE     (*(volatile uint32_t *)0xE000EDD4u)
#define SAU_RNR      (*(volatile uint32_t *)0xE000EDD8u)
#define SAU_RBAR     (*(volatile uint32_t *)0xE000EDDCu)
#define SAU_RLAR     (*(volatile uint32_t *)0xE000EDE0u)

/* RCC (alias sécurisé 0x56028000) : AHB3ENSR, bit RISAFENS (horloge des RISAF) */
#define RCC_AHB3ENSR (*(volatile uint32_t *)0x56028A58u)
#define RISAFENS     (1u << 14)
/* RISAF3 : pare-feu de l'AXISRAM2 (1 Mo, granularité 4 Ko), région de base x = 1..7 à
 * 0x40 + 0x40 * (x - 1) : CFGR (BREN bit 0, SEC bit 8, PRIVCy 16-23), STARTR, ENDR (décalages
 * dans l'AXISRAM2), CIDCFGR (RDENCy 0-7, WRENCy 16-23). STARTR / ENDR ignorés si BREN = 1. */
#define RISAF3       0x54028000u
#define RISAF_REG(x, off) (*(volatile uint32_t *)(RISAF3 + 0x40u * (x) + (off)))
#define CFGR    0x00u
#define STARTR  0x04u
#define ENDR    0x08u
#define CIDCFGR 0x0Cu

#define NS_BASE  0x24100000u            /* moitié basse de l'AXISRAM2, alias non sécurisé */
#define NS_SIZE  0x00080000u
#define ns_vector_table ((const uint32_t *)NS_BASE)   /* table des vecteurs de nonsecure.elf */

volatile uint32_t secure_calls;          /* appels de secure_add reçus du monde NS */
volatile uint32_t secure_total;
volatile uint32_t secure_visits;         /* rappels du monde NS faits par secure_visit */
volatile uint32_t secure_ns_vtor;        /* VTOR_NS relu par le firmware (alias 0xE002ED08) */

typedef void __attribute__((cmse_nonsecure_call)) ns_call_t(void);

/* Fonctions d'entrée : le monde NS les appelle par leur veneer (SG) dans la zone NSC. */
int __attribute__((cmse_nonsecure_entry, noinline)) secure_add(int a, int b)
{
    secure_calls++;
    secure_total += (uint32_t)(a + b);
    return a + b;
}

void __attribute__((cmse_nonsecure_entry, noinline)) secure_visit(void (*callback)(void))
{
    ns_call_t *back = (ns_call_t *)cmse_nsfptr_create(callback);
    secure_visits++;
    back();                                  /* BLXNS : retour par FNC_RETURN */
}

static void risaf3_nonsecure(uint32_t first, uint32_t last)
{
    RCC_AHB3ENSR = RISAFENS;
    __asm volatile ("dsb" ::: "memory");
    RISAF_REG(1, CFGR) = 0u;                 /* région 1 coupée : bornes modifiables */
    RISAF_REG(1, STARTR) = first;
    RISAF_REG(1, ENDR) = last;
    RISAF_REG(1, CIDCFGR) = 0x00FF00FFu;     /* lecture et écriture pour tous les CID */
    RISAF_REG(1, CFGR) = 1u;                 /* BREN ; SEC = 0 : non sécurisée */
    __asm volatile ("dsb" ::: "memory");
}

/* Les régions du SAU n'ont pas de valeur de reset : sur la N6, la ROM de démarrage en laisse
 * actives (constaté : 3 à 7, dont 0x24104000-0x2FFFFFFF NS et 0x34108000-0x3FFFFFFF NSC). Une
 * adresse couverte par deux régions est sécurisée (ARMv8-M) : la pile NS en AUVIOL. Toutes
 * coupées d'abord. */
static void sau_clear(void)
{
    uint32_t n = SAU_TYPE & 0xFFu;
    for (uint32_t i = 0; i < n; i++) {
        SAU_RNR = i;
        SAU_RLAR = 0u;
    }
}

static void sau_region(uint32_t n, uint32_t base, uint32_t limit, int nsc)
{
    SAU_RNR = n;
    SAU_RBAR = base & ~0x1Fu;
    SAU_RLAR = (limit & ~0x1Fu) | (nsc ? 2u : 0u) | 1u;
}

static void __attribute__((noinline)) start_nonsecure(void)
{
    risaf3_nonsecure(0u, NS_SIZE - 1u);
    sau_clear();
    sau_region(0, (uint32_t)_sg_start, (uint32_t)_sg_end - 1u, 1);
    sau_region(1, NS_BASE, NS_BASE + NS_SIZE - 1u, 0);
    sau_region(2, 0x40000000u, 0x4FFFFFFFu, 0);
    SAU_RNR = 1u;                            /* sélection laissée sur une autre région que 0 */
    SAU_CTRL = 1u;                           /* ENABLE ; hors des régions : sécurisé */
    SCB_SHCSR |= (1u << 19) | (1u << 18) | (1u << 17) | (1u << 16);   /* Secure, Usage, Bus, MemManage */
    __asm volatile ("dsb\n\tisb" ::: "memory");
    SCB_NS_VTOR = (uint32_t)ns_vector_table;
    secure_ns_vtor = SCB_NS_VTOR;
    __asm volatile ("msr msp_ns, %0\n\t"
                    "msr msplim_ns, %1\n\t"
                    "msr psplim_ns, %1" :: "r" (ns_vector_table[0]), "r" (0u));
    ns_call_t *reset_ns = (ns_call_t *)cmse_nsfptr_create(ns_vector_table[1]);
    reset_ns();
}

int main(void)
{
    start_nonsecure();
    for (;;) {}
}

void Default_Handler(void) { for (;;) {} }
void HardFault_Handler(void) { for (;;) {} }
void MemManage_Handler(void) { for (;;) {} }
void BusFault_Handler(void) { for (;;) {} }
void UsageFault_Handler(void) { for (;;) {} }
void SecureFault_Handler(void) { for (;;) {} }

void reset_c(void)
{
    SCB_VTOR = (uint32_t)vector_table;
    __asm volatile ("dsb\n isb");
    for (uint32_t *dst = &_sbss; dst < &_ebss; ) *dst++ = 0;
    main();
    for (;;) {}
}

/* La ROM de démarrage peut laisser MSPLIM / PSPLIM au-dessus de notre pile (UsageFault au
 * premier empilement) : remis à zéro avant toute pile, comme ../nucleo-n6. */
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

__attribute__((section(".isr_vector"), used))
const void *vector_table[16] = {
    &_estack, Reset_Handler, Default_Handler, HardFault_Handler,
    MemManage_Handler, BusFault_Handler, UsageFault_Handler, SecureFault_Handler, 0, 0, 0,
    Default_Handler, Default_Handler, 0, Default_Handler, Default_Handler,
};

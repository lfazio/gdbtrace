/* Démo RISC-V pour QEMU virt (rv32imac) : même boucle que la démo Cortex-M (fib, delay,
 * compteur), une interruption de minuterie (CLINT, machine) qui compte les ticks, et des
 * fautes à la demande : `fault_kind` (écrite par le débogueur après l'arrivée dans main) à
 * 1 → instruction illégale, 2 → AMO mal alignée, 3 → faute d'accès en chargement (adresse sans
 * mémoire). Les traps sans gestion aboutissent dans fault_handler (boucle). */
#include <stdint.h>

#define CLINT_MTIMECMP (*(volatile uint64_t *)0x02004000u)   /* hart 0 */
#define CLINT_MTIME    (*(volatile uint64_t *)0x0200BFF8u)   /* 10 MHz sur virt */
#define TICK           10000u                                /* 1 ms */

struct sensor {
    int32_t value;
    uint8_t status;
};

volatile uint32_t counter;
volatile uint32_t ticks;
volatile uint32_t fault_kind;
struct sensor sensors[4];
volatile uint32_t last_cause, last_epc, last_tval;

uint32_t fib(uint32_t n)
{
    uint32_t a = 0, b = 1;
    for (uint32_t i = 0; i < n; i++) {
        uint32_t t = a + b;
        a = b;
        b = t;
    }
    return a;
}

static void update_sensor(struct sensor *s, uint32_t tick)
{
    s->value = (int32_t)fib(tick % 20);
    s->status = (uint8_t)(tick & 0xFF);
}

static void delay(volatile uint32_t n)
{
    while (n--) {}
}

static void timer_init(void)
{
    CLINT_MTIMECMP = CLINT_MTIME + TICK;
    __asm volatile ("csrs mie, %0" :: "r" (1u << 7));      /* MTIE */
    __asm volatile ("csrs mstatus, %0" :: "r" (1u << 3));  /* MIE */
}

static void provoke(uint32_t kind)
{
    volatile uint32_t sink;
    if (kind == 1) {
        __asm volatile (".word 0xFFFFFFFF");               /* instruction illégale */
    } else if (kind == 2) {
        /* QEMU accepte un chargement mal aligné ; une opération atomique (AMO), jamais */
        volatile uint8_t buf[8] = {0};
        uint32_t old;
        __asm volatile ("amoswap.w %0, zero, (%1)" : "=r" (old) : "r" (buf + 1) : "memory");
        sink = old;
    } else if (kind == 3) {
        sink = *(volatile uint32_t *)0x00080000u;          /* sans mémoire */
    }
    (void)sink;
}

void __attribute__((noinline)) fault_handler(uint32_t cause, uint32_t epc, uint32_t tval)
{
    last_cause = cause;
    last_epc = epc;
    last_tval = tval;
    for (;;) {}
}

/* mtvec : adresse alignée sur 4 octets (ses deux bits de poids faible donnent le mode) */
void __attribute__((interrupt("machine"), aligned(4))) trap_handler(void)
{
    uint32_t cause, epc, tval;
    __asm volatile ("csrr %0, mcause" : "=r" (cause));
    if (cause == 0x80000007u) {                            /* minuterie machine */
        CLINT_MTIMECMP = CLINT_MTIMECMP + TICK;
        ticks++;
        return;
    }
    __asm volatile ("csrr %0, mepc" : "=r" (epc));
    __asm volatile ("csrr %0, mtval" : "=r" (tval));
    fault_handler(cause, epc, tval);
}

int main(void)
{
    timer_init();
    for (;;) {
        counter++;
        update_sensor(&sensors[counter % 4], counter);
        if (fault_kind) {
            uint32_t k = fault_kind;
            fault_kind = 0;
            provoke(k);
        }
        delay(1000);
    }
}

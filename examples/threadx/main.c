/*
 * Démo ThreadX de GdbTrace (QEMU mps2-an385, Cortex-M3, 25 MHz, tick de 1 ms ; Cortex-M4F avec
 * un thread « fpu » en plus : QEMU mps2-an386, et Nucleo-F446RE à 16 MHz).
 *
 *   consumer (prio 3) : attend cmd_queue                         -> file (cmd_queue)
 *   producer (prio 4) : envoie un message toutes les 10 ms         -> délai
 *   worker   (prio 4) : prend data_mutex, worker_step(), 5 ms     -> Running au breakpoint
 *   waiter   (prio 6) : attend un drapeau de events (worker)       -> drapeaux (events)
 *   sleeper  (prio 8) : se suspend                                 -> Suspended
 *   hog      (prio 9) : beaucoup de pile, puis attend done_sem     -> sémaphore (done_sem)
 * Piles prises dans stack_pool (tx_byte_allocate), remplies de 0xEF (marque de pile).
 *
 * Changements de thread (TX_ENABLE_EXECUTION_CHANGE_NOTIFY) : _tx_execution_thread_enter écrit
 * le thread entrant sur le port ITM 31 et dans `gdbtrace_task_log` (même format que la démo
 * FreeRTOS), horodaté en cycles (SysTick et ticks), `gdbtrace_task_log_hz` = CPU_HZ.
 */
#include <stdint.h>

#include "tx_api.h"

#ifndef CPU_HZ
#define CPU_HZ        25000000u                     /* nucleo-f446 : 16 MHz (HSI), Makefile */
#endif
#define TICK_HZ       1000u
#define STACK         1024u

static TX_THREAD consumer, producer, worker, waiter, sleeper, hog;
static TX_QUEUE cmd_queue;
static TX_SEMAPHORE done_sem;
static TX_MUTEX data_mutex;
static TX_EVENT_FLAGS_GROUP events;
static TX_BYTE_POOL stack_pool;
static UCHAR pool_memory[8 * STACK + 1024];
static ULONG queue_storage[8];

volatile uint32_t produced, consumed, worked, shared_data, woken, hog_sum;
volatile uint32_t fault_kind;                       /* écrit par le débogueur : 1 = faute */

/* ---- ITM (inerte tant que le débogueur n'a pas activé l'ITM et le port) */
#define ITM_PORT32(n)  (*(volatile uint32_t *)(0xE0000000u + 4u * (n)))
#define ITM_TER        (*(volatile uint32_t *)0xE0000E00u)
#define ITM_TCR        (*(volatile uint32_t *)0xE0000E80u)
#define GDBTRACE_TASK_PORT 31u

static void itm_u32(unsigned port, uint32_t value)
{
    if (!((ITM_TCR & 1u) && (ITM_TER & (1u << port)))) {
        return;
    }
    while (ITM_PORT32(port) == 0u) {}
    ITM_PORT32(port) = value;
}

/* ---- journal des changements de thread (vue Temps des tâches) */
#define GDBTRACE_TASK_LOG_SIZE   256u
#define GDBTRACE_TASK_LOG_MAGIC  0x47544C31u        /* « GTL1 » */

struct gdbtrace_task_entry {
    uint32_t ts;
    uint32_t tcb;
};

struct gdbtrace_task_log {
    uint32_t magic;
    uint32_t size;
    volatile uint32_t head;
    struct gdbtrace_task_entry e[GDBTRACE_TASK_LOG_SIZE];
};

struct gdbtrace_task_log gdbtrace_task_log;
__attribute__((used)) const volatile uint32_t gdbtrace_task_log_hz = CPU_HZ;

#define SYST_CSR   (*(volatile uint32_t *)0xE000E010u)
#define SYST_RVR   (*(volatile uint32_t *)0xE000E014u)
#define SYST_CVR   (*(volatile uint32_t *)0xE000E018u)
#define SCB_ICSR   (*(volatile uint32_t *)0xE000ED04u)
#define SCB_SHPR3  (*(volatile uint32_t *)0xE000ED20u)
#define PENDSTSET  (1u << 26)

extern volatile ULONG _tx_timer_system_clock;
extern TX_THREAD *_tx_thread_current_ptr;

/* Cycles depuis le démarrage : ticks × période de SysTick + ce que le compteur a déjà fait du
 * tick en cours (comme la démo FreeRTOS). Appelée interruptions masquées (PendSV). */
static uint32_t gdbtrace_cycles(void)
{
    uint32_t ticks = _tx_timer_system_clock;
    uint32_t period = (SYST_RVR & 0xFFFFFFu) + 1u;
    uint32_t pending = SCB_ICSR & PENDSTSET;
    uint32_t cvr = SYST_CVR & 0xFFFFFFu;
    if (!pending && (SCB_ICSR & PENDSTSET)) {
        pending = 1u;
        cvr = SYST_CVR & 0xFFFFFFu;
    }
    return (ticks + (pending ? 1u : 0u)) * period + (period - 1u - cvr);
}

void _tx_execution_thread_enter(void)
{
    struct gdbtrace_task_log *log = &gdbtrace_task_log;
    uint32_t tcb = (uint32_t)_tx_thread_current_ptr;
    uint32_t head = log->head;

    itm_u32(GDBTRACE_TASK_PORT, tcb);
    if (log->magic != GDBTRACE_TASK_LOG_MAGIC) {
        (void)gdbtrace_task_log_hz;
        log->size = GDBTRACE_TASK_LOG_SIZE;
        head = 0u;
        log->magic = GDBTRACE_TASK_LOG_MAGIC;
    }
    log->e[head & (GDBTRACE_TASK_LOG_SIZE - 1u)].ts = gdbtrace_cycles();
    log->e[head & (GDBTRACE_TASK_LOG_SIZE - 1u)].tcb = tcb;
    __asm volatile ("dmb" ::: "memory");
    log->head = head + 1u;
}

void _tx_execution_thread_exit(void) {}
void _tx_execution_isr_enter(void) {}
void _tx_execution_isr_exit(void) {}
void _tx_execution_initialize(void) {}

/* ---- initialisation de bas niveau (appelée par tx_kernel_enter) et SysTick */
extern VOID *_tx_initialize_unused_memory;
extern VOID *_tx_thread_system_stack_ptr;
extern uint32_t _estack, _ebss;
VOID _tx_timer_interrupt(VOID);

void _tx_initialize_low_level(void)
{
    __asm volatile ("cpsid i");
    _tx_initialize_unused_memory = (VOID *)&_ebss;
    _tx_thread_system_stack_ptr = (VOID *)&_estack;      /* pile des interruptions (MSP) */
    SYST_RVR = CPU_HZ / TICK_HZ - 1u;
    SYST_CVR = 0u;
    SYST_CSR = 7u;                                       /* horloge du cœur, interruption */
    SCB_SHPR3 = 0x40FF0000u;                             /* SysTick 0x40, PendSV 0xFF (la plus basse) */
}

void SysTick_Handler(void)
{
    _tx_execution_isr_enter();
    _tx_timer_interrupt();
    _tx_execution_isr_exit();
}

/* ---- threads */
__attribute__((noinline)) uint32_t worker_step(uint32_t n)
{
    uint32_t a = 0, b = 1;
    for (uint32_t i = 0; i < n % 24; i++) {
        uint32_t t = a + b;
        a = b;
        b = t;
    }
    shared_data = a;
    worked++;
    return a;
}

__attribute__((noinline)) static void provoke_fault(void)
{
    *(volatile uint32_t *)0xFFFFFFF0u = 1u;              /* écriture hors de toute mémoire */
}

static void consumer_entry(ULONG arg)
{
    for (;;) {
        ULONG msg;
        tx_queue_receive(&cmd_queue, &msg, TX_WAIT_FOREVER);
        consumed += msg;
    }
}

static void producer_entry(ULONG arg)
{
    for (;;) {
        ULONG msg = 1;
        produced++;
        tx_queue_send(&cmd_queue, &msg, TX_NO_WAIT);
        tx_thread_sleep(10);
    }
}

static void worker_entry(ULONG arg)
{
    for (;;) {
        tx_mutex_get(&data_mutex, TX_WAIT_FOREVER);
        worker_step(worked);
        tx_mutex_put(&data_mutex);
        if (fault_kind) {
            provoke_fault();
        }
        if (worked % 8u == 0u) {
            tx_event_flags_set(&events, 0x1u, TX_OR);
        }
        tx_thread_sleep(5);
    }
}

static void waiter_entry(ULONG arg)
{
    for (;;) {
        ULONG actual;
        tx_event_flags_get(&events, 0x1u, TX_OR_CLEAR, &actual, TX_WAIT_FOREVER);
        woken++;
    }
}

static void sleeper_entry(ULONG arg)
{
    tx_thread_suspend(tx_thread_identify());           /* jamais repris */
}

/* Utilise volontairement une grande partie de la pile de « hog ». */
__attribute__((noinline)) static uint32_t hog_fill(void)
{
    volatile uint32_t big[160];
    for (unsigned i = 0; i < 160; i++) {
        big[i] = i * 3u;
    }
    uint32_t s = 0;
    for (unsigned i = 0; i < 160; i++) {
        s += big[i];
    }
    return s;
}

static void hog_entry(ULONG arg)
{
    hog_sum = hog_fill();
    for (;;) {
        tx_semaphore_get(&done_sem, TX_WAIT_FOREVER);   /* jamais donné */
    }
}

#ifdef GDBTRACE_FPU_TASK
/* fpu (prio 5, threadx-m4f.elf seulement) : s16-s31 chargés, attend 20 ms -> délai (contexte
 * FPU sauvé par le port ; ../common/gdbtrace_fpu.c). Placé ici pour ne pas décaler les lignes
 * des threads, citées par les tests. */
#include "../common/gdbtrace_fpu.h"

static TX_THREAD fpu;

static void fpu_block(uint32_t ticks)
{
    tx_thread_sleep(ticks);
}

static void fpu_entry(ULONG arg)
{
    for (;;) {
        gdbtrace_fpu_round(fpu_block, 20);
    }
}
#endif

static void create(TX_THREAD *t, CHAR *name, VOID (*entry)(ULONG), UINT prio, ULONG size)
{
    VOID *stack;
    tx_byte_allocate(&stack_pool, &stack, size, TX_NO_WAIT);
    tx_thread_create(t, name, entry, 0, stack, size, prio, prio, TX_NO_TIME_SLICE, TX_AUTO_START);
}

void tx_application_define(void *first_unused_memory)
{
    tx_byte_pool_create(&stack_pool, "stack_pool", pool_memory, sizeof(pool_memory));
    tx_queue_create(&cmd_queue, "cmd_queue", TX_1_ULONG, queue_storage, sizeof(queue_storage));
    tx_semaphore_create(&done_sem, "done_sem", 0);
    tx_mutex_create(&data_mutex, "data_mutex", TX_INHERIT);
    tx_event_flags_create(&events, "events");
    create(&consumer, "consumer", consumer_entry, 3, STACK);
    create(&producer, "producer", producer_entry, 4, STACK);
    create(&worker, "worker", worker_entry, 4, STACK);
    create(&waiter, "waiter", waiter_entry, 6, STACK);
    create(&sleeper, "sleeper", sleeper_entry, 8, 512);
    create(&hog, "hog", hog_entry, 9, STACK);
#ifdef GDBTRACE_FPU_TASK
    create(&fpu, "fpu", fpu_entry, 5, STACK);
#endif
}

int main(void)
{
    tx_kernel_enter();                                    /* ne revient pas */
    return 0;
}

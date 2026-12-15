/*
 * Démo Zephyr de GdbTrace (QEMU mps2-an385, Cortex-M3, 25 MHz, tick de 1 ms).
 *
 *   consumer (prio 3) : attend cmd_q                              -> Blocked (cmd_q)
 *   producer (prio 4) : envoie un message toutes les 10 ms         -> délai (k_msleep)
 *   worker   (prio 4) : prend data_mutex, worker_step(), 5 ms     -> Running au breakpoint
 *   sleeper  (prio 8) : se suspend                                 -> Suspended
 *   hog      (prio 9) : beaucoup de pile, puis attend done_sem     -> Blocked (done_sem)
 *   main     (prio 0) : faute à la demande (fault_kind), 50 ms
 *
 * Changements de thread (CONFIG_TRACING_USER) : sys_trace_thread_switched_in_user écrit le
 * thread entrant dans `gdbtrace_task_log` (même format que la démo FreeRTOS), horodaté par
 * k_cycle_get_32 (cycles du SysTick, `gdbtrace_task_log_hz`).
 */
#include <stdint.h>
#include <zephyr/kernel.h>

#define STACK 1024

K_MSGQ_DEFINE(cmd_q, sizeof(uint32_t), 8, 4);
K_SEM_DEFINE(done_sem, 0, 1);
K_MUTEX_DEFINE(data_mutex);

volatile uint32_t produced, consumed, worked, shared_data, hog_sum;
volatile uint32_t fault_kind;                       /* écrit par le débogueur : 1 = faute */
/* pile jamais utilisée (k_thread_stack_space_get), relevée par chaque thread avant qu'il ne se
 * bloque : référence des tests (tests/test_zephyr.py) */
enum { ID_CONSUMER, ID_PRODUCER, ID_WORKER, ID_SLEEPER, ID_HOG, ID_MAIN, N_IDS };
volatile uint32_t stack_free[N_IDS];

static void record_stack(int id)
{
    size_t unused;
    if (k_thread_stack_space_get(k_current_get(), &unused) == 0) {
        stack_free[id] = (uint32_t)unused;
    }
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
__attribute__((used)) const volatile uint32_t gdbtrace_task_log_hz =
    CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC;

void sys_trace_thread_switched_in_user(void)
{
    struct gdbtrace_task_log *log = &gdbtrace_task_log;
    uint32_t head = log->head;

    if (log->magic != GDBTRACE_TASK_LOG_MAGIC) {
        (void)gdbtrace_task_log_hz;
        log->size = GDBTRACE_TASK_LOG_SIZE;
        head = 0u;
        log->magic = GDBTRACE_TASK_LOG_MAGIC;
    }
    log->e[head & (GDBTRACE_TASK_LOG_SIZE - 1u)].ts = k_cycle_get_32();
    log->e[head & (GDBTRACE_TASK_LOG_SIZE - 1u)].tcb = (uint32_t)k_current_get();
    __asm volatile ("dmb" ::: "memory");
    log->head = head + 1u;
}

void sys_trace_thread_switched_out_user(void) {}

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

static void consumer_entry(void *a, void *b, void *c)
{
    for (;;) {
        uint32_t msg;
        record_stack(ID_CONSUMER);
        k_msgq_get(&cmd_q, &msg, K_FOREVER);
        consumed += msg;
    }
}

static void producer_entry(void *a, void *b, void *c)
{
    for (;;) {
        uint32_t msg = 1;
        produced++;
        k_msgq_put(&cmd_q, &msg, K_NO_WAIT);
        record_stack(ID_PRODUCER);
        k_msleep(10);
    }
}

static void worker_entry(void *a, void *b, void *c)
{
    for (;;) {
        k_mutex_lock(&data_mutex, K_FOREVER);
        worker_step(worked);
        k_mutex_unlock(&data_mutex);
        record_stack(ID_WORKER);
        k_msleep(5);
    }
}

static void sleeper_entry(void *a, void *b, void *c)
{
    record_stack(ID_SLEEPER);
    k_thread_suspend(k_current_get());                  /* jamais repris */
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

static void hog_entry(void *a, void *b, void *c)
{
    hog_sum = hog_fill();
    record_stack(ID_HOG);
    for (;;) {
        k_sem_take(&done_sem, K_FOREVER);               /* jamais donné */
    }
}

#ifdef GDBTRACE_FPU_TASK
/* fpu (prio 5, zephyr-m4f.elf seulement) : s16-s31 chargés, attend 20 ms -> délai (contexte
 * FPU sauvé par le noyau, CONFIG_FPU_SHARING ; ../common/gdbtrace_fpu.c). Placé ici pour ne pas
 * décaler les lignes des threads, citées par les tests. */
#include "../../common/gdbtrace_fpu.h"

static void fpu_block(uint32_t ms)
{
    k_msleep((int32_t)ms);
}

static void fpu_entry(void *a, void *b, void *c)
{
    for (;;) {
        gdbtrace_fpu_round(fpu_block, 20);
    }
}

K_THREAD_DEFINE(fpu, STACK, fpu_entry, NULL, NULL, NULL, 5, K_FP_REGS, 0);
#endif

K_THREAD_DEFINE(consumer, STACK, consumer_entry, NULL, NULL, NULL, 3, 0, 0);
K_THREAD_DEFINE(producer, STACK, producer_entry, NULL, NULL, NULL, 4, 0, 0);
K_THREAD_DEFINE(worker, STACK, worker_entry, NULL, NULL, NULL, 4, 0, 0);
K_THREAD_DEFINE(sleeper, 512, sleeper_entry, NULL, NULL, NULL, 8, 0, 0);
K_THREAD_DEFINE(hog, STACK, hog_entry, NULL, NULL, NULL, 9, 0, 0);

int main(void)
{
    for (;;) {
        if (fault_kind) {
            provoke_fault();
        }
        record_stack(ID_MAIN);
        k_msleep(50);
    }
    return 0;
}

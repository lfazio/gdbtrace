/*
 * Démo RIOT de GdbTrace (carte microbit sous QEMU, ou une Nucleo).
 *
 *   consumer (prio 5) : attend les messages de producer          -> Receive (message)
 *   producer (prio 6) : envoie un message toutes les 10 ms         -> Sleeping / Mutex (ztimer)
 *   worker   (prio 6) : prend data_mutex, worker_step(), 5 ms     -> Running au breakpoint
 *   sleeper  (prio 8) : thread_sleep()                             -> Sleeping
 *   hog      (prio 9) : beaucoup de pile, puis attend hog_lock     -> Mutex (hog_lock)
 *   main     (prio 7) : tient hog_lock, faute à la demande (fault_kind)
 *
 * Chaque changement de thread est journalisé dans `gdbtrace_task_log` (même format que la démo
 * FreeRTOS) : thread_t entrant et horodatage en µs (ztimer_usec), fréquence déclarée par
 * `gdbtrace_task_log_hz`. GdbTrace le lit en marche (vue Temps des tâches).
 */
#include <stdint.h>

#include "msg.h"
#include "mutex.h"
#include "sched.h"
#include "thread.h"
#include "ztimer.h"

#define STACK 768

static char consumer_stack[STACK], producer_stack[STACK], worker_stack[STACK];
static char sleeper_stack[512], hog_stack[1024];
static msg_t consumer_queue[8];
static kernel_pid_t consumer_pid;

static mutex_t data_mutex = MUTEX_INIT;
static mutex_t hog_lock = MUTEX_INIT;             /* pris par main : hog l'attend toujours */

volatile uint32_t produced, consumed, worked, shared_data;
volatile uint32_t fault_kind;                       /* écrit par le débogueur : 1 = faute */
volatile uint32_t hog_sum;
/* pile jamais utilisée de chaque thread (thread_measure_stack_free, par pid), relevée avant
 * qu'il ne se bloque : référence des tests (tests/test_riot.py) */
volatile uint32_t stack_free[8];

static void record_stack(void)
{
    stack_free[thread_getpid()] = thread_measure_stack_free(thread_get_active());
}

/* ---- journal des changements de thread (vue Temps des tâches, sans ITM sur le M0) */
#define GDBTRACE_TASK_LOG_SIZE   128u
#define GDBTRACE_TASK_LOG_MAGIC  0x47544C31u        /* « GTL1 » */

struct gdbtrace_task_entry {
    uint32_t ts;                                    /* µs (ztimer_usec), 32 bits */
    uint32_t tcb;                                   /* thread_t entrant */
};

struct gdbtrace_task_log {
    uint32_t magic;
    uint32_t size;
    volatile uint32_t head;
    struct gdbtrace_task_entry e[GDBTRACE_TASK_LOG_SIZE];
};

struct gdbtrace_task_log gdbtrace_task_log;
/* fréquence des horodatages du journal (sinon GdbTrace prend celle du cœur) ; lue par le
 * crochet pour que l'éditeur de liens la garde (--gc-sections) */
__attribute__((used)) const volatile uint32_t gdbtrace_task_log_hz = 1000000u;

static void gdbtrace_sched_cb(kernel_pid_t active, kernel_pid_t next)
{
    (void)active;
    if (next == KERNEL_PID_UNDEF) {
        return;
    }
    struct gdbtrace_task_log *log = &gdbtrace_task_log;
    uint32_t head = log->head;
    if (log->magic != GDBTRACE_TASK_LOG_MAGIC) {
        (void)gdbtrace_task_log_hz;
        log->size = GDBTRACE_TASK_LOG_SIZE;
        head = 0u;
        log->magic = GDBTRACE_TASK_LOG_MAGIC;
    }
    log->e[head & (GDBTRACE_TASK_LOG_SIZE - 1u)].ts = ztimer_now(ZTIMER_USEC);
    log->e[head & (GDBTRACE_TASK_LOG_SIZE - 1u)].tcb = (uint32_t)thread_get(next);
    __asm volatile ("dmb" ::: "memory");            /* l'entrée avant l'indice */
    log->head = head + 1u;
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

static void *consumer(void *arg)
{
    (void)arg;
    msg_init_queue(consumer_queue, 8);
    for (;;) {
        msg_t m;
        record_stack();
        msg_receive(&m);
        consumed += m.content.value;
    }
    return NULL;
}

static void *producer(void *arg)
{
    (void)arg;
    for (;;) {
        msg_t m = { .content.value = 1 };
        produced++;
        msg_send(&m, consumer_pid);
        record_stack();
        ztimer_sleep(ZTIMER_MSEC, 10);
    }
    return NULL;
}

static void *worker(void *arg)
{
    (void)arg;
    for (;;) {
        mutex_lock(&data_mutex);
        worker_step(worked);
        mutex_unlock(&data_mutex);
        record_stack();
        ztimer_sleep(ZTIMER_MSEC, 5);
    }
    return NULL;
}

static void *sleeper(void *arg)
{
    (void)arg;
    record_stack();
    thread_sleep();                                 /* jamais réveillé */
    return NULL;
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

static void *hog(void *arg)
{
    (void)arg;
    hog_sum = hog_fill();
    record_stack();
    for (;;) {                                      /* attend toujours (main le tient) */
        mutex_lock(&hog_lock);
        mutex_unlock(&hog_lock);
    }
    return NULL;
}

#ifdef MODULE_CORTEXM_FPU
/* fpu (prio 6, cartes à FPU : nucleo-f446re) : s16-s31 chargés, attend 20 ms -> Sleeping
 * (contexte FPU sauvé par isr_pendsv ; fpu.c, ../common/gdbtrace_fpu.c). Placé ici pour ne pas
 * décaler les lignes des threads, citées par les tests. */
#include "../common/gdbtrace_fpu.h"

static char fpu_stack[STACK];

static void fpu_block(uint32_t ms)
{
    ztimer_sleep(ZTIMER_MSEC, ms);
}

static void *fpu(void *arg)
{
    (void)arg;
    for (;;) {
        gdbtrace_fpu_round(fpu_block, 20);
    }
    return NULL;
}
#endif

__attribute__((noinline)) static void provoke_fault(void)
{
    *(volatile uint32_t *)0xFFFFFFF0u = 1u;         /* écriture hors de toute mémoire */
}

int main(void)
{
    ztimer_acquire(ZTIMER_USEC);                    /* horodatages du journal */
    sched_register_cb(gdbtrace_sched_cb);
    mutex_lock(&hog_lock);
    consumer_pid = thread_create(consumer_stack, sizeof(consumer_stack), 5, 0, consumer, NULL,
                                 "consumer");
    thread_create(producer_stack, sizeof(producer_stack), 6, 0, producer, NULL, "producer");
    thread_create(worker_stack, sizeof(worker_stack), 6, 0, worker, NULL, "worker");
    thread_create(sleeper_stack, sizeof(sleeper_stack), 8, 0, sleeper, NULL, "sleeper");
    thread_create(hog_stack, sizeof(hog_stack), 9, 0, hog, NULL, "hog");
#ifdef MODULE_CORTEXM_FPU
    thread_create(fpu_stack, sizeof(fpu_stack), 6, 0, fpu, NULL, "fpu");
#endif
    for (;;) {
        if (fault_kind) {
            provoke_fault();
        }
        record_stack();
        ztimer_sleep(ZTIMER_MSEC, 50);
    }
    return 0;
}

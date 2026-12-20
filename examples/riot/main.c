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
 * Chaque changement de thread est journalisé dans `gdbtrace_task_log` (task_log.c, l'écrivain
 * commun ../common/gdbtrace_task_log.c) : thread_t entrant et horodatage en µs (ztimer_usec),
 * fréquence déclarée par `gdbtrace_task_log_hz` ; 0 quand plus aucun thread n'est prêt
 * (sched_arch_idle : temps inactif). GdbTrace le lit en marche (vue Temps des tâches) et à
 * l'arrêt (trace par tâche).
 */
#include <stdint.h>

#include "../common/gdbtrace_task_log.h"

#include "msg.h"
#include "mutex.h"
#include "sched.h"
#include "thread.h"
#include "ztimer.h"

#define STACK 768
#define NO_YIELD THREAD_CREATE_WOUT_YIELD  /* tous créés avant que le premier ne s'exécute */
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
/* fréquence des horodatages du journal (sinon GdbTrace prend celle du cœur) ; lue par le
 * crochet pour que l'éditeur de liens la garde (--gc-sections) */
__attribute__((used)) const volatile uint32_t gdbtrace_task_log_hz = 1000000u;

/* Aucun thread prêt (sched_run va attendre dans sched_arch_idle) : ni le thread retiré, ni
 * un autre n'est sur la file d'exécution. */
static int gdbtrace_none_ready(void)
{
    for (kernel_pid_t pid = KERNEL_PID_FIRST; pid <= KERNEL_PID_LAST; pid++) {
        thread_t *t = thread_get(pid);
        if (t != NULL && thread_is_active(t)) {
            return 0;
        }
    }
    return 1;
}

static void gdbtrace_sched_cb(kernel_pid_t active, kernel_pid_t next)
{
    (void)active;
    (void)gdbtrace_task_log_hz;
    if (next == KERNEL_PID_UNDEF) {                 /* thread retiré (_unschedule) */
        if (gdbtrace_none_ready()) {
            gdbtrace_task_log_write(0u, ztimer_now(ZTIMER_USEC));
        }
        return;
    }
    gdbtrace_task_log_write((uint32_t)thread_get(next), ztimer_now(ZTIMER_USEC));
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
    consumer_pid = thread_create(consumer_stack, sizeof(consumer_stack), 5, NO_YIELD, consumer, NULL,
                                 "consumer");
    thread_create(producer_stack, sizeof(producer_stack), 6, NO_YIELD, producer, NULL, "producer");
    thread_create(worker_stack, sizeof(worker_stack), 6, NO_YIELD, worker, NULL, "worker");
    thread_create(sleeper_stack, sizeof(sleeper_stack), 8, NO_YIELD, sleeper, NULL, "sleeper");
    thread_create(hog_stack, sizeof(hog_stack), 9, NO_YIELD, hog, NULL, "hog");
#ifdef MODULE_CORTEXM_FPU
    thread_create(fpu_stack, sizeof(fpu_stack), 6, NO_YIELD, fpu, NULL, "fpu");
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

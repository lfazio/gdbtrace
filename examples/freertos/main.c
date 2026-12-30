/* Firmware de démo FreeRTOS pour gdbtrace (QEMU mps2-an385 ; aussi RISC-V, QEMU virt :
 * ../riscv, sans ITM, journal des tâches horodaté par mtime).
 *
 * Tâches aux états variés, pour la vue RTOS :
 *   producer (prio 2) : envoie dans cmd_queue puis attend 10 ms        -> Blocked (délai)
 *   consumer (prio 3) : attend cmd_queue                               -> Blocked (queue)
 *   worker   (prio 2) : prend data_mutex, calcule, attend 5 ms         -> Running / Blocked
 *   sleeper  (prio 1) : se suspend                                     -> Suspended
 *   hog      (prio 1) : utilise beaucoup de pile, attend done_sem      -> Blocked (sémaphore)
 *   + IDLE (prio 0) et Tmr Svc (prio 4), et un timer logiciel périodique.
 *
 * Chaque tâche range sa high-water mark (en mots) dans stack_hwm[] : référence pour les tests.
 */
#include <stdint.h>
#include <string.h>

#include "FreeRTOS.h"
#include "task.h"
#include "queue.h"
#include "semphr.h"
#include "timers.h"

#include "../common/gdbtrace_rtt.h"
#include "../common/gdbtrace_task_log.h"

/* Pile d'une tâche, en mots : un firmware à qui la RAM manque la divise. */
#ifndef GDBTRACE_STACK
#define GDBTRACE_STACK(words) (words)
#endif
#ifndef GDBTRACE_DEEP       /* appels emboîtés de « hog », de 100 octets de pile et plus */
#define GDBTRACE_DEEP 6
#endif

enum { ID_PRODUCER, ID_CONSUMER, ID_WORKER, ID_SLEEPER, ID_HOG, ID_IDLE, N_IDS };

struct command {
    uint32_t seq;
    uint32_t arg;
};

QueueHandle_t cmd_queue;
SemaphoreHandle_t data_mutex;
SemaphoreHandle_t done_sem;
TimerHandle_t blink_timer;
TaskHandle_t task_handles[N_IDS];

volatile UBaseType_t stack_hwm[N_IDS];   /* uxTaskGetStackHighWaterMark(), en mots */
volatile uint32_t produced, consumed, worked, blinks;
volatile uint32_t shared_data;

static void record_hwm(int id)
{
    stack_hwm[id] = uxTaskGetStackHighWaterMark(NULL);
}

/* ---- Sortie ITM (printf sans UART, broche SWO), à la manière de CMSIS ITM_SendChar.
 * Inerte tant que le débogueur n'a pas activé l'ITM et le port (ITM_TCR.ITMENA, ITM_TER) :
 * c'est le cas sous QEMU, qui n'émule pas l'ITM (registres lus à 0). */
#define ITM_PORT8(n)   (*(volatile uint8_t *)(0xE0000000u + 4u * (n)))
#define ITM_PORT32(n)  (*(volatile uint32_t *)(0xE0000000u + 4u * (n)))
#define ITM_TER        (*(volatile uint32_t *)0xE0000E00u)
#define ITM_TCR        (*(volatile uint32_t *)0xE0000E80u)

static int itm_enabled(unsigned port)
{
#if defined(__ARM_ARCH_6M__) || defined(__riscv)
    /* Cortex-M0/M0+ (ARMv6-M) : pas d'ITM, et sa zone du PPB est réservée (un accès peut
     * provoquer une HardFault) : la sortie ITM reste muette sans y toucher. */
    (void)port;
    return 0;
#else
    return (ITM_TCR & 1u) && (ITM_TER & (1u << port));
#endif
}

static void itm_putc(unsigned port, char c)
{
    while (ITM_PORT32(port) == 0u) {}      /* FIFO du port prêt */
    ITM_PORT8(port) = (uint8_t)c;
}

void itm_puts(unsigned port, const char *s)
{
    if (!itm_enabled(port)) {
        return;
    }
    while (*s) {
        itm_putc(port, *s++);
    }
}

void itm_u32(unsigned port, uint32_t value)
{
    if (!itm_enabled(port)) {
        return;
    }
    while (ITM_PORT32(port) == 0u) {}
    ITM_PORT32(port) = value;
}

/* ---- Temps par tâche (GdbTrace, vue Temps des tâches, trace par tâche) : à chaque
 * changement de tâche, le noyau appelle traceTASK_SWITCHED_IN() (FreeRTOSConfig.h) avec le
 * compte de ses ticks.
 * - l'adresse du TCB qui prend le processeur part sur le port ITM GDBTRACE_TASK_PORT ; avec
 *   l'horodatage ITM, GdbTrace en tire le temps de chaque tâche ;
 * - l'horodatage (cycles, d'après SysTick et le compte des ticks) et le TCB sont aussi écrits
 *   dans l'anneau en RAM `gdbtrace_task_log` (../common/gdbtrace_task_log.c), que GdbTrace lit
 *   en marche par le canal mémoire (sans ITM, ou sans capture SWO), et à l'arrêt pour nommer
 *   la tâche de chaque partie de la trace d'instructions.
 * Dans les deux cas, GdbTrace relit le nom de la tâche dans son TCB. */
#if defined(__riscv)
/* RISC-V : mtime du CLINT (QEMU virt : 10 MHz, configCPU_CLOCK_HZ de ../riscv), mot de poids
 * faible ; les ticks ne servent pas. */
#define GT_MTIME_LO   (*(volatile uint32_t *)0x0200BFF8u)
static uint32_t gdbtrace_cycles(uint32_t ticks)
{
    (void)ticks;
    return GT_MTIME_LO;
}
#else
#define GT_SYST_RVR   (*(volatile uint32_t *)0xE000E014u)
#define GT_SYST_CVR   (*(volatile uint32_t *)0xE000E018u)
#define GT_SCB_ICSR   (*(volatile uint32_t *)0xE000ED04u)
#define GT_PENDSTSET  (1u << 26)

/* Cycles depuis le démarrage de l'ordonnanceur : ticks × période de SysTick + ce que le
 * compteur (décroissant) a déjà fait du tick en cours. Appelée interruptions masquées
 * (changement de contexte) : un tick en attente est compté. */
static uint32_t gdbtrace_cycles(uint32_t ticks)
{
    uint32_t period = (GT_SYST_RVR & 0xFFFFFFu) + 1u;
    uint32_t pending = GT_SCB_ICSR & GT_PENDSTSET;
    uint32_t cvr = GT_SYST_CVR & 0xFFFFFFu;
    if (!pending && (GT_SCB_ICSR & GT_PENDSTSET)) {      /* repassé par zéro entre-temps */
        pending = 1u;
        cvr = GT_SYST_CVR & 0xFFFFFFu;
    }
    if (pending) {
        ticks++;
    }
    return ticks * period + (period - 1u - cvr);
}
#endif

void gdbtrace_task_switched_in(void *tcb, uint32_t ticks)
{
    itm_u32(GDBTRACE_TASK_PORT, (uint32_t)tcb);
    gdbtrace_task_log_write((uint32_t)tcb, gdbtrace_cycles(ticks));
}

static char *u32_to_dec(uint32_t v, char *end)
{
    *--end = '\0';
    do {
        *--end = (char)('0' + v % 10u);
        v /= 10u;
    } while (v);
    return end;
}

/* Aligné sur 128 octets : tient dans un seul bloc de cette taille, celui que prend le filtre ETM
 * par le DWT d'un M3/M4, quel que soit le compilateur. */
__attribute__((aligned(128))) uint32_t worker_step(uint32_t n)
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

static void producer_task(void *arg)
{
    (void)arg;
    struct command cmd = { 0, 0 };
    for (;;) {
        cmd.seq++;
        cmd.arg = cmd.seq * 3;
        xQueueSend(cmd_queue, &cmd, portMAX_DELAY);
        produced++;
        record_hwm(ID_PRODUCER);
        vTaskDelay(pdMS_TO_TICKS(10));
    }
}

static void consumer_task(void *arg)
{
    (void)arg;
    struct command cmd;
    for (;;) {
        if (xQueueReceive(cmd_queue, &cmd, portMAX_DELAY) == pdPASS) {
            consumed += cmd.arg;
            if ((cmd.seq % 8) == 0) {
                char num[12];
                const char *n = u32_to_dec(cmd.seq, num + sizeof num);
                itm_puts(0, "consumer: commande ");
                itm_puts(0, n);
                itm_puts(0, "\n");
                rtt_puts("consumer: commande ");    /* aussi par le RTT (vue Terminal, --rtt) */
                rtt_puts(n);
                rtt_puts("\n");
                xSemaphoreGive(done_sem);
            }
        }
        record_hwm(ID_CONSUMER);
    }
}

static void worker_task(void *arg)
{
    (void)arg;
    uint32_t n = 0;
    for (;;) {
        xSemaphoreTake(data_mutex, portMAX_DELAY);
        itm_u32(1, worker_step(n++));      /* valeur brute sur le port ITM 1 */
        xSemaphoreGive(data_mutex);
        record_hwm(ID_WORKER);
        vTaskDelay(pdMS_TO_TICKS(5));
    }
}

static void sleeper_task(void *arg)
{
    (void)arg;
    record_hwm(ID_SLEEPER);
    for (;;) {
        vTaskSuspend(NULL);
    }
}

/* Utilise volontairement une grande partie de la pile de « hog ». */
static uint32_t __attribute__((noinline)) deep_work(uint32_t depth)
{
    volatile uint8_t scratch[96];
    memset((void *)scratch, (int)depth, sizeof scratch);
    if (depth == 0) {
        return scratch[0];
    }
    return scratch[depth % sizeof scratch] + deep_work(depth - 1);
}

static void hog_task(void *arg)
{
    (void)arg;
    for (;;) {
        deep_work(GDBTRACE_DEEP);
        record_hwm(ID_HOG);
        xSemaphoreTake(done_sem, portMAX_DELAY);
    }
}

#ifdef GDBTRACE_FPU_TASK
/* fpu (prio 2, freertos-m4f.elf seulement) : s16-s31 chargés, attend 20 ms -> Blocked
 * (contexte FPU sauvé par le port ; ../common/gdbtrace_fpu.c). Placée ici pour ne pas décaler
 * les lignes des tâches, citées par les tests. */
#include "../common/gdbtrace_fpu.h"

TaskHandle_t fpu_handle;

static void fpu_block(uint32_t ms)
{
    vTaskDelay(pdMS_TO_TICKS(ms));
}

/* Des valeurs connues dans s16-s31 pendant chaque blocage : le contexte sauvé de la tâche
 * suspendue doit les rendre (vues Registres, task_context, follow_task). */
static void fpu_task(void *arg)
{
    (void)arg;
    for (;;) {
        gdbtrace_fpu_round(fpu_block, 20);
    }
}
#endif

static void blink_cb(TimerHandle_t t)
{
    (void)t;
    blinks++;
}

void vApplicationIdleHook(void)
{
    record_hwm(ID_IDLE);
}

void vApplicationStackOverflowHook(TaskHandle_t task, char *name)
{
    (void)task;
    (void)name;
    taskDISABLE_INTERRUPTS();
    for (;;) {}
}

void vApplicationMallocFailedHook(void)
{
    taskDISABLE_INTERRUPTS();
    for (;;) {}
}

int main(void)
{
    cmd_queue = xQueueCreate(4, sizeof(struct command));
    data_mutex = xSemaphoreCreateMutex();
    done_sem = xSemaphoreCreateBinary();
    vQueueAddToRegistry(cmd_queue, "cmd_queue");
    vQueueAddToRegistry(data_mutex, "data_mutex");
    vQueueAddToRegistry(done_sem, "done_sem");

    xTaskCreate(producer_task, "producer", GDBTRACE_STACK(256), NULL, 2, &task_handles[ID_PRODUCER]);
    xTaskCreate(consumer_task, "consumer", GDBTRACE_STACK(256), NULL, 3, &task_handles[ID_CONSUMER]);
    xTaskCreate(worker_task, "worker", GDBTRACE_STACK(256), NULL, 2, &task_handles[ID_WORKER]);
    xTaskCreate(sleeper_task, "sleeper", GDBTRACE_STACK(160), NULL, 1, &task_handles[ID_SLEEPER]);
#ifdef __riscv
    /* RISC-V : cadres de 128 octets de deep_work(6) et contexte de 31 mots sur la pile de la
     * tâche ; une interruption au plus profond dépasserait 256 mots (vApplicationStackOverflowHook) */
    xTaskCreate(hog_task, "hog", GDBTRACE_STACK(320), NULL, 1, &task_handles[ID_HOG]);
#else
    xTaskCreate(hog_task, "hog", GDBTRACE_STACK(256), NULL, 1, &task_handles[ID_HOG]);
#endif
#ifdef GDBTRACE_FPU_TASK
    xTaskCreate(fpu_task, "fpu", GDBTRACE_STACK(256), NULL, 2, &fpu_handle);
#endif

    blink_timer = xTimerCreate("blink", pdMS_TO_TICKS(100), pdTRUE, NULL, blink_cb);
    xTimerStart(blink_timer, 0);

    vTaskStartScheduler();
    for (;;) {}
}

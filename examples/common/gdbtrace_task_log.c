/* Journal des changements de tâche de GdbTrace (voir gdbtrace_task_log.h). */
#include "gdbtrace_task_log.h"

struct gdbtrace_task_log gdbtrace_task_log;

#if defined(__riscv)
#define GT_LOG_BARRIER()  __asm volatile ("fence" ::: "memory")
#else
#define GT_LOG_BARRIER()  __asm volatile ("dmb" ::: "memory")
#endif

__attribute__((noinline, used)) void gdbtrace_task_log_write(uint32_t tcb, uint32_t ts)
{
    struct gdbtrace_task_log *log = &gdbtrace_task_log;
    uint32_t head = log->head;

    if (log->magic != GDBTRACE_TASK_LOG_MAGIC) {
        log->size = GDBTRACE_TASK_LOG_SIZE;
        head = 0u;
        log->magic = GDBTRACE_TASK_LOG_MAGIC;
    }
    log->e[head & (GDBTRACE_TASK_LOG_SIZE - 1u)].ts = ts;
    log->e[head & (GDBTRACE_TASK_LOG_SIZE - 1u)].tcb = tcb;
    GT_LOG_BARRIER();                                    /* l'entrée avant l'indice */
    log->head = head + 1u;
}

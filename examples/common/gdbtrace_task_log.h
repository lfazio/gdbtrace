/* Journal des changements de tâche de GdbTrace : anneau `gdbtrace_task_log` en RAM.
 *
 * Le crochet de changement de tâche du RTOS appelle `gdbtrace_task_log_write(tcb, ts)` :
 * bloc de contrôle de la tâche qui prend le processeur (0 : aucune, le cœur attend), et
 * horodatage 32 bits (fréquence déclarée par `gdbtrace_task_log_hz`, sinon celle du cœur).
 * GdbTrace le lit en marche par le canal mémoire et à l'arrêt :
 * - vue Temps des tâches (sans capture SWO, ou sur un Cortex-M0/M0+ sans ITM) ;
 * - trace par tâche : chaque appel de `gdbtrace_task_log_write` vu dans la trace
 *   d'instructions est une entrée du journal, la n-ième écriture tracée la n-ième entrée.
 * Une entrée par appel, sans exception : un autre firmware peut reprendre ce fichier tel quel,
 * ou garder son écrivain et le nommer à GdbTrace (`--task-hook`). */
#ifndef GDBTRACE_TASK_LOG_H
#define GDBTRACE_TASK_LOG_H

#include <stdint.h>

#ifndef GDBTRACE_TASK_LOG_SIZE
#define GDBTRACE_TASK_LOG_SIZE   256u           /* entrées (puissance de 2) : 2 Ko */
#endif
#define GDBTRACE_TASK_LOG_MAGIC  0x47544C31u    /* « GTL1 » */

struct gdbtrace_task_entry {
    uint32_t ts;                    /* horodatage (32 bits, GdbTrace déroule les tours) */
    uint32_t tcb;                   /* bloc de contrôle entrant, 0 : inactif */
};

struct gdbtrace_task_log {
    uint32_t magic;                 /* écrit au premier changement de tâche */
    uint32_t size;                  /* entrées de l'anneau */
    volatile uint32_t head;         /* entrées écrites depuis le démarrage */
    struct gdbtrace_task_entry e[GDBTRACE_TASK_LOG_SIZE];
};

extern struct gdbtrace_task_log gdbtrace_task_log;

/* Une entrée du journal (appelée par le crochet du RTOS, interruptions masquées ou dans le
 * gestionnaire du changement de contexte). Jamais développée en ligne : GdbTrace reconnaît
 * chaque écriture dans la trace à l'entrée de cette fonction. */
void gdbtrace_task_log_write(uint32_t tcb, uint32_t ts);

#endif /* GDBTRACE_TASK_LOG_H */

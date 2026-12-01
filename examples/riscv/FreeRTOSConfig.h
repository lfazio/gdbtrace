/* Configuration FreeRTOS de la démo RISC-V de gdbtrace (QEMU virt, rv32imac) : mêmes tâches
 * que ../freertos (main.c partagé), port GCC/RISC-V, minuterie du CLINT. */
#ifndef FREERTOS_CONFIG_H
#define FREERTOS_CONFIG_H

#ifndef __ASSEMBLER__                  /* inclus aussi par portASM.S */
#include <stdint.h>
#endif

/* CLINT de QEMU virt : mtime à 10 MHz. Le port RISC-V compte les incréments de mtime par tick
 * avec configCPU_CLOCK_HZ : c'est la fréquence de mtime, pas celle du cœur. */
#define configMTIME_BASE_ADDRESS                ( 0x0200BFF8UL )
#define configMTIMECMP_BASE_ADDRESS             ( 0x02004000UL )
#define configCPU_CLOCK_HZ                      10000000UL
#define configTICK_RATE_HZ                      1000
#define configISR_STACK_SIZE_WORDS              512
#define configUSE_PREEMPTION                    1
#define configUSE_TIME_SLICING                  1
#define configMAX_PRIORITIES                    5
#define configMINIMAL_STACK_SIZE                160      /* en mots */
#define configMAX_TASK_NAME_LEN                 12
#define configTICK_TYPE_WIDTH_IN_BITS           TICK_TYPE_WIDTH_32_BITS
#define configIDLE_SHOULD_YIELD                 1

/* Mémoire */
#define configSUPPORT_DYNAMIC_ALLOCATION        1
#define configSUPPORT_STATIC_ALLOCATION         0
#define configTOTAL_HEAP_SIZE                   ( 32 * 1024 )

/* Ce qui intéresse un débogueur « OS aware » */
#define configUSE_TRACE_FACILITY                1    /* uxTCBNumber, ucQueueType */
#define configRECORD_STACK_HIGH_ADDRESS         1    /* pxEndOfStack : taille de pile connue */
#define configCHECK_FOR_STACK_OVERFLOW          2    /* piles remplies de 0xA5 */
#define configQUEUE_REGISTRY_SIZE               8    /* noms des queues/sémaphores/mutex */
#define configGENERATE_RUN_TIME_STATS           1    /* ulRunTimeCounter par tâche */

/* Compteur de temps d'exécution : mtime (mot de poids faible) */
#define portCONFIGURE_TIMER_FOR_RUN_TIME_STATS()
#define portGET_RUN_TIME_COUNTER_VALUE()        ( *( volatile uint32_t * ) configMTIME_BASE_ADDRESS )

/* Fonctionnalités */
#define configUSE_MUTEXES                       1
#define configUSE_RECURSIVE_MUTEXES             1
#define configUSE_COUNTING_SEMAPHORES           1
#define configUSE_TASK_NOTIFICATIONS            1
#define configUSE_IDLE_HOOK                     1
#define configUSE_TICK_HOOK                     0
#define configUSE_MALLOC_FAILED_HOOK            1
#define configUSE_TIMERS                        1
#define configTIMER_TASK_PRIORITY               4
#define configTIMER_QUEUE_LENGTH                8
#define configTIMER_TASK_STACK_DEPTH            256

#define INCLUDE_vTaskDelay                      1
#define INCLUDE_vTaskDelayUntil                 1
#define INCLUDE_vTaskSuspend                    1
#define INCLUDE_vTaskDelete                     1
#define INCLUDE_uxTaskPriorityGet               1
#define INCLUDE_uxTaskGetStackHighWaterMark     1
#define INCLUDE_xTaskGetCurrentTaskHandle       1
#define INCLUDE_xTaskGetIdleTaskHandle          1

#define configASSERT( x )    if( ( x ) == 0 ) { taskDISABLE_INTERRUPTS(); for( ; ; ) { } }

/* GdbTrace : temps par tâche (vue Temps des tâches). Pas d'ITM sur un RISC-V : le TCB entrant
 * et l'horodatage (mtime) vont dans l'anneau gdbtrace_task_log en RAM (main.c). */
#define GDBTRACE_TASK_PORT                      31
#ifndef __ASSEMBLER__
void gdbtrace_task_switched_in(void *tcb, uint32_t ticks);
#endif
#define traceTASK_SWITCHED_IN()                 gdbtrace_task_switched_in((void *)pxCurrentTCB, \
                                                    (uint32_t)(xTickCount + xPendedTicks))

#endif /* FREERTOS_CONFIG_H */

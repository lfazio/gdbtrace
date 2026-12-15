/* Contexte flottant d'une tâche (démos M4F sous QEMU mps2-an386, et cartes à FPU) : voir
 * gdbtrace_fpu.c. Seulement avec une FPU matérielle (__ARM_FP). */
#ifndef GDBTRACE_FPU_H
#define GDBTRACE_FPU_H

#include <stdint.h>

extern float gdbtrace_fpu_in[16], gdbtrace_fpu_out[16];
extern volatile uint32_t gdbtrace_fpu_rounds, gdbtrace_fpu_errors;

/* Un tour : s16-s31 chargés avec des valeurs connues (gdbtrace_fpu_in), `block(arg)` (appel
 * bloquant du RTOS), puis s16-s31 relus dans gdbtrace_fpu_out et comparés. */
void gdbtrace_fpu_round(void (*block)(uint32_t), uint32_t arg);

#endif

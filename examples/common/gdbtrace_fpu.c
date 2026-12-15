/* Contexte flottant d'une tâche, pour éprouver la lecture de s16-s31 (et du cadre matériel
 * étendu) d'une tâche suspendue : FreeRTOS (port CM4F), ThreadX et Zephyr (FPU_SHARING) les
 * sauvent au changement de contexte quand EXC_RETURN.FType vaut 0.
 *
 * gdbtrace_fpu_hold() charge s16-s31 (callee-saved de l'AAPCS : vivants à travers l'appel
 * bloquant), appelle la fonction bloquante du RTOS, puis relit s16-s31. Écrite en assembleur :
 * le compilateur ne garantit pas de valeurs à soi dans ces registres. L'étiquette
 * `gdbtrace_fpu_blocking` est l'appel bloquant : un arrêt là, tâche courante, montre les
 * valeurs que le contexte sauvé de la tâche doit rendre une fois suspendue. */
#include "gdbtrace_fpu.h"

#ifdef __ARM_FP

float gdbtrace_fpu_in[16], gdbtrace_fpu_out[16];
volatile uint32_t gdbtrace_fpu_rounds, gdbtrace_fpu_errors;

void gdbtrace_fpu_hold(const float *in, float *out, void (*block)(uint32_t), uint32_t arg);

__asm__(
    "  .syntax unified\n"
    "  .text\n"
    "  .align 2\n"
    "  .global gdbtrace_fpu_hold\n"
    "  .thumb_func\n"
    "  .type gdbtrace_fpu_hold, %function\n"
    "gdbtrace_fpu_hold:\n"
    "  .cfi_startproc\n"
    "  push {r4, r5, r6, lr}\n"
    "  .cfi_def_cfa_offset 16\n"
    "  .cfi_offset 14, -4\n"
    "  .cfi_offset 6, -8\n"
    "  .cfi_offset 5, -12\n"
    "  .cfi_offset 4, -16\n"
    "  vpush {s16-s31}\n"
    "  .cfi_def_cfa_offset 80\n"
    "  .cfi_offset 264, -80\n"            /* d8-d15 (numéros DWARF 256 + n) */
    "  .cfi_offset 265, -72\n"
    "  .cfi_offset 266, -64\n"
    "  .cfi_offset 267, -56\n"
    "  .cfi_offset 268, -48\n"
    "  .cfi_offset 269, -40\n"
    "  .cfi_offset 270, -32\n"
    "  .cfi_offset 271, -24\n"
    "  mov r4, r1\n"
    "  vldm r0, {s16-s31}\n"
    "  mov r0, r3\n"
    "  .global gdbtrace_fpu_blocking\n"
    "gdbtrace_fpu_blocking:\n"
    "  blx r2\n"
    "  vstm r4, {s16-s31}\n"
    "  vpop {s16-s31}\n"
    "  .cfi_def_cfa_offset 16\n"
    "  pop {r4, r5, r6, pc}\n"
    "  .cfi_endproc\n"
    "  .size gdbtrace_fpu_hold, .-gdbtrace_fpu_hold\n");

void gdbtrace_fpu_round(void (*block)(uint32_t), uint32_t arg)
{
    for (int i = 0; i < 16; i++) {
        gdbtrace_fpu_in[i] = (float)gdbtrace_fpu_rounds + 0.25f * (float)(i + 16);
    }
    gdbtrace_fpu_hold(gdbtrace_fpu_in, gdbtrace_fpu_out, block, arg);
    for (int i = 0; i < 16; i++) {
        if (gdbtrace_fpu_out[i] != gdbtrace_fpu_in[i]) {
            gdbtrace_fpu_errors++;
        }
    }
    gdbtrace_fpu_rounds++;
}

#endif

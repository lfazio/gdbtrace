/* Démarrage : pile, pointeur global, .bss à zéro, vecteur des traps (mode direct), main.
 * GDBTRACE_FREERTOS (freertos.elf) : gestionnaire de traps du port FreeRTOS. */
    .section .text.start, "ax"
    .globl _start
_start:
    .option push
    .option norelax
    la gp, __global_pointer$
    .option pop
    la sp, _stack_top
    la t0, _sbss
    la t1, _ebss
1:  bgeu t0, t1, 2f
    sw zero, 0(t0)
    addi t0, t0, 4
    j 1b
2:
#ifdef GDBTRACE_FREERTOS
    la t0, freertos_risc_v_trap_handler   /* port GCC/RISC-V : traps et changements de tâche */
#else
    la t0, trap_handler
#endif
    csrw mtvec, t0
    call main
3:  j 3b

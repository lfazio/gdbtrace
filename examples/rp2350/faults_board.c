/* Démo des fautes (../faults/main.c) sur le RP2350 : un gestionnaire par faute, aux noms de la
 * table des vecteurs du Pico SDK (crt0.S), pour que la vue Faute montre lequel a été pris. Ceux
 * du SDK s'arrêtent sur un BKPT (HardFault) ou partagent un seul gestionnaire (les autres). */
void isr_hardfault(void) { for (;;) {} }
void isr_memmanage(void) { for (;;) {} }
void isr_busfault(void) { for (;;) {} }
void isr_usagefault(void) { for (;;) {} }

# À faire

## Port de trace de la RP2350 en 4 bits (sonde debugprobe)

État au 2026-12-24 (jalon 23, étape 13 ; [RP2350-Zero](https://github.com/lfazio/gdbtrace/wiki/RP2350-Zero)) :

- Câblage juste : GPIO 1-5 de la cible → GPIO 7-11 de la sonde, vérifié broche par broche (chaque
  broche de la cible menée à 0 puis à 1, entrées de la sonde relues).
- Capture juste en 1, 2 et 4 bits : décodée sans erreur, identique à OpenCSD.
- 4 bits, cible à 30 MHz : une session propre sur six après le dernier déplacement du connecteur.
  Les écritures SWD vers la cible échouent quand le port porte de vraies données : surtout le
  vidage du TPIU (FFCR.FOnMan) à chaque arrêt, aussi les broches GPIO4/5 et la mise en marche de
  l'ETM. 2 bits sur les mêmes fils : trois sessions sur trois propres.
- Port de la cible qui bat avec de vraies données, capture de la sonde **arrêtée** : SWD mort
  (OpenOCD lit DPIDR, n'examine plus les cœurs). Port au repos (synchros seules : en 4 bits, seuls
  TRACECLK et TRACEDATA3 bougent) : SWD propre (0 échec sur 600 lectures). SWD à 5 MHz, port
  éteint : 0 échec sur 800.
- Écarté :
  - la charge de la sonde (SWD mort avec sa capture arrêtée) ;
  - l'horloge SWD (2 MHz au lieu de 5) et celle de la cible (24 MHz au lieu de 30) ;
  - le périphérique de capture : le bruit vient des sorties de la cible et des fils, quel que soit
    ce qui les lit. Ni les timers de la RP2350 (pas de capture d'entrée ; PWM : comptage sur une
    broche), ni QMI (maître de mémoire QSPI), ni PL022 (1 bit, esclave au plus clk_peri / 12)
    n'échantillonnent un bus DDR de 4 bits à 15 MHz : seul le PIO le fait.
- Hypothèse : retour de masse commun (cinq lignes qui commutent, un seul fil de masse partagé avec
  le SWD). Pads de la cible déjà au plus faible (2 mA, front lent).
- Prochain essai (matériel) : un ou deux fils de masse le long du faisceau de trace ; sinon des
  résistances série de 33 à 47 Ω côté cible. Puis :

  ```bash
  .venv/bin/python -m pytest tests/test_board_rp2350.py -k probe --boards=require
  ```

  et une série de sessions de `configs/rp2350-zero-probe.yaml` (chacune se connecte après la
  précédente, cible laissée en marche).
- En attendant : `--etm-width 2`, ou la FIFO de capture (`--etm-port etr`, aucune broche menée,
  anneau de 32 Ko).
- SWD mort (port de la cible qui bat) : reset de secours par RP_AP,
  `openocd -c "set RESCUE 1" -f configs/rp2350-zero.cfg -c shutdown` (parfois plusieurs essais),
  puis reprogrammer `examples/rp2350/rp2350.elf`.
- Wiki à reprendre après l'essai : il dit « environ une session sur deux » en 4 bits.
- Mesuré de nouveau le 2026-12-24 (mêmes fils) : 1 bit aussi, environ une session sur deux en
  échec (écriture SWD refusée au calibrage, ou Go qui ne revient pas), même taux avec le code du
  commit c380500 (worktree) : le câblage s'est dégradé. Chaque accès SWD pendant que le port bat
  compte (le funnel réécrit à chaque reprise suffisait à faire échouer des sessions).

## Logiciel

Faits le 2026-12-24, fonctions du Cortex-M33 sur la RP2350-Zero (à valider par le commit) :

- Démos des fautes et du terminal par le Pico SDK (`faults-rp2350.elf`, `terminal-rp2350.elf`) ;
  `tests/test_board_faults.py -k rp2350` : vraies fautes (vector catch), faute dans une tâche, vue
  Faute, semihosting d'OpenOCD. Faute 8 (écriture à 0x30000000) : BusFault précise sur le M33.
- Port FreeRTOS ARMv8-M (ARM_CM33_NTZ, ARM_CM55_NTZ) : contexte d'une tâche suspendue (PSPLIM,
  EXC_RETURN, r4-r11, s16-s31) ; lu jusqu'ici comme ARM_CM3, donc faux sur la N6 aussi.
- Cœur 1 remis à zéro par `multicore_launch_core1` derrière sa session : montré arrêté alors qu'il
  tournait. `CoreSet.resync` (DHCSR) relance sa session, dit.
- FIFO de capture : un cœur qui tourne sans arrêt croisé reste hors du funnel pour l'exécution (sa
  boucle remplissait l'anneau : 0 instruction du cœur 0 dans le GUI), dit.
- Journal des tâches : après reset ou programmation, l'anneau en RAM est celui de l'exécution
  précédente (noms des tâches faits d'octets du code dans le GUI) : oublié, noms relus au
  redémarrage.
- 21 tests du GUI sur la RP2350 (`-k gui`), Var.TRACE par la FIFO dans la session d'un cœur.
- À vérifier sur la N6 : les contextes des tâches suspendues par le port ARM_CM55_NTZ
  (`tests/test_board_n6.py`, suivi d'une tâche).

## Cartes

- Étape 17 du plan : la sonde RP2350 sur le port parallèle de la Nucleo-F746ZG (PE2 = TRACECLK,
  PE3-PE6 = TRACED0-3 ; cœur à 16 MHz). Vérifier d'abord, dans la documentation du Cortex-M7, le
  mode continu du formateur de son TPIU (la sonde n'a pas de TRACECTL).
- Nucleo-G070RB : jamais branchée (`tests/test_board_m0.py -k g070`, puis l'écriture de ses option
  bytes, `GDBTRACE_OB_WRITE=1`).
- Trace de deux cœurs sur un STM32H7 : pas de carte.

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

## Logiciel

Faits le 2026-12-24 (à valider par le commit) :

- « Arrêt croisé interne » intermittent de `test_breakpoint_stops_both_cores` : Break de tous
  (`CoreSet.halt_all`) interrompait aussi le cœur que son CTI venait d'arrêter, avant que le serveur
  l'ait vu ; OpenOCD de Raspberry Pi appliquait cette interruption à la reprise suivante (arrêt
  SIGINT ~20 ms après le Go), et chaque session jugeait l'arrêt de l'autre interne (deux Go sur
  douze juste après un Break de tous). Corrigé : CTI armés, seul le premier cœur est interrompu,
  l'arrêt des autres attendu (`cti.HALT_WAIT`). 0 sur 24 à la même séquence, 14 passes des tests
  de la RP2350 sur 14.
- Fin de session à plusieurs cœurs : la déconnexion d'un cœur l'arrête (désarmer son CTI) et son
  CTI arrêtait l'autre ; avec `--go`, un cœur restait arrêté (cœur 0 : 0 tick en 0,5 s). Corrigé :
  `cti.release` (tous arrêtés ensemble, CTI désarmés, relancés avec `--go`) avant les
  déconnexions ; un cœur qui part (`Session._leaving`) n'est plus attendu par le jugement ; `--go`
  relance tous les cœurs (`go_all`).
- Journal : « ETM (ETMv4) vers la FIFO de capture » ou « vers le port de trace (sonde
  debugprobe) » au lieu de « vers l'ETR » (`EtmConfig.sink`).
- `tests/opencsd.py` : `trc_pkt_lister` lancé dans le répertoire du snapshot (il y écrit son
  journal `trc_pkt_lister.ppl`, même avec `-logstdout` ; 5,8 Go à la racine, supprimés).

## Cartes

- Étape 17 du plan : la sonde RP2350 sur le port parallèle de la Nucleo-F746ZG (PE2 = TRACECLK,
  PE3-PE6 = TRACED0-3 ; cœur à 16 MHz). Vérifier d'abord, dans la documentation du Cortex-M7, le
  mode continu du formateur de son TPIU (la sonde n'a pas de TRACECTL).
- Nucleo-G070RB : jamais branchée (`tests/test_board_m0.py -k g070`, puis l'écriture de ses option
  bytes, `GDBTRACE_OB_WRITE=1`).
- Trace de deux cœurs sur un STM32H7 : pas de carte.

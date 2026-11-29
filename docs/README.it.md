# Imou Locale per Home Assistant

[English guide](../README.md)

**Guarda la diretta, ricevi gli eventi di movimento e regola la telecamera Imou da Home Assistant sulla rete locale.** L’integrazione gira sul server Home Assistant e si collega direttamente all’indirizzo IP della telecamera con il suo nome utente e la sua password locali.

Collaudata sulla **Imou IPC-K2EC-4H1W** con **Home Assistant Core 2026.11.3**. Su altri modelli i controlli disponibili possono variare.

![Controlli e sensori Imou Locale in Home Assistant](screenshots/overview.png)

*Dashboard di esempio con stati simulati.* Per riprodurla, apri l’editor di configurazione testuale di una nuova dashboard, incolla lo [YAML di esempio](dashboard-example.yaml) e sostituisci gli ID dimostrativi con quelli presenti nella pagina del tuo dispositivo.

## Funzioni

| Funzione | Cosa trovi in Home Assistant |
| --- | --- |
| Video | Diretta e istantanee del flusso principale e di quello secondario. Sul modello collaudato il principale usa H.265 e il secondario H.264. |
| Rilevamento | Movimento, persona e veicolo possono attivare le automazioni. Per ciascuno è disponibile anche l’ora dell’ultimo evento. **Connessione eventi** indica se la sottoscrizione agli eventi della telecamera è attiva. |
| Aree di movimento | Attivazione del rilevamento, della registrazione e delle foto su movimento. Sensibilità regolabile e quattro aree modificabili su una griglia di 22 × 18 celle. |
| Movimento PTZ | Rotazione, inclinazione, zoom, arresto e lettura della posizione. Il modello collaudato espone 25 slot per richiamare inquadrature memorizzate. |
| Immagine e suono | Luminosità, contrasto, saturazione e tonalità per profilo. In base al firmware sono disponibili anche visione notturna, volumi di microfono e altoparlante e un impulso della sirena con pulsante di arresto. |
| microSD | Capacità, spazio utilizzato, spazio libero e indice delle registrazioni per data e ora. Se la telecamera omette lo spazio libero, HA lo calcola sottraendo i byte utilizzati dalla capacità e imposta l’attributo `estimated` a `true`. |

## Installazione

### Aggiungi il repository personalizzato

**[Apri Imou Locale in Home Assistant](https://my.home-assistant.io/redirect/hacs_repository/?owner=MicheleMercuri&repository=imou-locale-home-assistant&category=integration)**. Il collegamento apre il Marketplace integrato da Home Assistant 2026.11 in poi, oppure HACS sulle installazioni precedenti che lo utilizzano. Entrambi richiedono che il repository GitHub sia pubblico. Durante la revisione privata puoi usare lo ZIP descritto sotto.

Per aggiungere il repository a mano, copia questo indirizzo.

```text
https://github.com/MicheleMercuri/imou-locale-home-assistant
```

- **Home Assistant 2026.11 o successivo.** Apri **Impostazioni → Marketplace → Aggiungi da link**. Se richiesto, collega GitHub. Incolla l’indirizzo e premi **Aggiungi**. Se compare la scelta del tipo, seleziona **Integrazione**. Apri **Imou Locale** e premi **Installa**.
- **Versioni precedenti con HACS.** Apri **HACS → ⋮ → Repository personalizzati**. Incolla l’indirizzo, scegli **Integrazione** e premi **Aggiungi**. Apri **Imou Locale**, premi **Scarica** e riavvia Home Assistant.

### Installa dallo ZIP

1. Scarica **`imou-locale-2.0.7.zip`** dalla [release 2.0.7](https://github.com/MicheleMercuri/imou-locale-home-assistant/releases/tag/v2.0.7).
2. Estrailo nella cartella di configurazione di Home Assistant, accanto a `configuration.yaml`. Verifica che il percorso finale sia `custom_components/imou_locale/manifest.json`, poi riavvia Home Assistant.

## Collega la telecamera

Dopo l’installazione completa il modulo di configurazione. Puoi aprirlo anche da **Impostazioni → Dispositivi e servizi → Aggiungi integrazione → Imou Locale**. Inserisci **indirizzo IPv4 locale**, **porta TCP** (predefinita `37777`), **nome utente** e **password locali della telecamera**. Home Assistant verifica queste credenziali prima di aggiungere il dispositivo.

<img src="screenshots/setup.png" alt="Configurazione di Imou Locale con indirizzo IP, porta TCP, nome utente e password della telecamera" width="520">

Il server Home Assistant deve poter raggiungere la porta di controllo e, per la diretta, anche la porta RTSP della telecamera (di norma `554/TCP`). Terminata la configurazione puoi chiudere il browser.

## Uso

**Automazioni di movimento.** Scegli il *sensore binario* di movimento, persona o veicolo come attivatore. Un inizio o un impulso lo porta a `on`, la fine lo riporta a `off`. Se manca la fine, il sensore torna a `off` 15 minuti dopo l’ultimo inizio o impulso. Se cade il canale eventi, i sensori in diretta passano a `unavailable`. I sensori dell’*ultimo rilevamento* conservano invece l’orario di ricezione dell’ultimo evento. Alla prima installazione ogni orario risulta `unknown` fino al primo evento corrispondente.

**Richiamo di un’inquadratura.** Scegli il numero in **Slot preset PTZ**. La telecamera si muove quando premi **Richiama preset selezionato**. Il selettore mostra gli slot supportati dal firmware. Il modello collaudato non comunica quali contengano già una posizione.

**Azioni.** Apri **Strumenti per sviluppatori → Azioni** e cerca `imou_locale`.

| Azione | Uso |
| --- | --- |
| `imou_locale.get_position` | Legge le coordinate orizzontale e verticale nelle unità native della telecamera. |
| `imou_locale.goto_preset` / `imou_locale.save_preset` | Richiama uno slot o salva la posizione corrente. Il salvataggio in uno slot occupato o dal contenuto sconosciuto richiede conferma della sovrascrittura. |
| `imou_locale.get_motion_region` / `imou_locale.set_motion_region` | Legge o sostituisce la griglia di una singola area di rilevamento. |
| `imou_locale.list_recordings` | Restituisce inizio, fine e durata delle clip per la data e l’ora locali richieste. Il campo `complete` indica se la telecamera ha confermato la fine dell’elenco. |

## Problemi comuni e limiti del firmware

- **La configurazione non si collega.** Verifica che il server Home Assistant raggiunga indirizzo e porta di controllo. Inserisci le credenziali di accesso locale alla telecamera. La configurazione verifica anche il permesso di lettura delle impostazioni di rilevamento movimento.
- **Il browser non riproduce il flusso principale.** Prova il flusso secondario. Sul modello collaudato usa H.264, utile con i browser privi di decodifica H.265.
- **Manca un comando.** Le entità disponibili dipendono dal firmware. Il LED di stato è in sola lettura. Sul modello collaudato non è stato verificato un comando locale funzionante per privacy, inseguimento automatico, audio in uscita verso la telecamera, riproduzione o esportazione delle clip microSD.

Per segnalare un problema indica modello della telecamera, firmware, versione di Home Assistant e azione che ha restituito l’errore. Prima di condividere i log rimuovi le credenziali e gli URL autenticati dei flussi video.

## Crediti e licenza

Imou Locale è un progetto indipendente distribuito con [licenza MIT](../LICENSE). Il trasporto locale deriva da [open-dahua-h5a](https://github.com/wojciehm/open-dahua-h5a/tree/3f39442d3c27c0cee89542ec6e30745fd1ff65f7) di Wojciech Marusiak. Il componente include la [licenza MIT originale della libreria](../custom_components/imou_locale/_vendor/LICENSE).

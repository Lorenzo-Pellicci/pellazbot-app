# PELLAZBOT

Controlla prodotti esauriti su Amazon.it e li compra quando tornano disponibili, entro i limiti che scegli.

## Su un altro PC

Serve Windows 10 o 11. Dal repository: Code > Download ZIP, poi **estrai tutta la cartella** e apri `Avvia.cmd`. La prima volta
scarica da solo Python e ciò che manca, senza toccare il resto del PC. Se Windows avvisa che il file è sconosciuto: «Ulteriori
informazioni» > «Esegui comunque». **Non passare mai ad altri la tua cartella `dati`.**

Gli aggiornamenti si installano da soli quando spegni e riapri PELLAZBOT. In fondo a **Impostazioni** vedi la versione e, se qualcosa non è
andato, il motivo. Se quella riga manca hai una copia vecchia: spegni PELLAZBOT, scarica di nuovo lo ZIP, estrailo e copia tutto
il suo contenuto nella cartella che usi già, sostituendo i file. La tua cartella `dati` non viene toccata.

## Come si usa

Doppio clic sull'icona **PELLAZBOT**: si apre l'HUD, senza finestre nere. Se chiudi la finestra **PELLAZBOT continua a lavorare**: resta
la sua icona vicino all'orologio (se non la vedi, è sotto la freccetta ^). Un clic riapre la finestra; tasto destro > **Spegni** lo
chiude del tutto, portando prima a termine un ordine già iniziato. L'icona si può copiare sul desktop; la cartella invece deve
restare dov'è: se la sposti, riapri una volta `Avvia.cmd`.

**Aggiornamenti**: a ogni accensione PELLAZBOT prende da solo l'ultima versione; prodotti, limiti e accesso ad Amazon restano com'erano.
Se resta acceso a lungo, un avviso dice quando ce n'è una: spegnilo e riaprilo. Se la versione nuova non parte, torna alla precedente.

`Avvia.cmd` serve solo la prima volta su un PC, o per ricreare l'icona se manca. Avvia Python, senza eseguibili fatti in casa: gli antivirus li bloccano.

1. **Impostazioni** (l'ingranaggio in alto a destra) > **Account Amazon** > **Accedi**: la password la scrivi solo nella finestra di Amazon. Controlla indirizzo e pagamento predefiniti,
   **disattiva 1-Click** e tieni il **carrello vuoto** (alcune pagine si comprano solo passando da lì).
2. **Aggiungi** uno o più prodotti: incolla i link (fino a 150 insieme) e scegli il prezzo massimo, oppure un calo in percentuale.
   Con il calo, il riferimento è il primo prezzo visto dal venditore scelto; finché non lo conosce, non compra.
   Ogni controllo dura circa 4 secondi: 100 prodotti sono un giro di circa 7 minuti.
   Puoi incollare anche il link di una **Lista dei desideri** condivisa: vedi sotto.
   Il venditore può essere solo Amazon, Amazon e altri negozi che scrivi tu, solo quei negozi, oppure chiunque. Copia il nome
   del negozio dalla pagina del prodotto: deve essere identico.
   **Pezzi, al massimo**: se ne chiedi 5 e Amazon ne offre uno, compra quello e continua a cercare gli altri. Sono ordini separati: la
   spedizione può ripetersi, e se c'è un limite per cliente Amazon può annullare quelli dopo il primo. Se Amazon segnala un ordine
   uguale a uno recente, il bot si ferma e ti avvisa, a meno che non stia comprando i pezzi successivi che hai chiesto: allora conferma.
   Dopo un ordine riuscito riprova subito, senza aspettare il giro successivo.
   **Finché ce n'è**: compra a ogni ritorno, fino a 5 pezzi per ordine, e si ferma solo alla **spesa massima totale**. Regolala prima.
   Con **Impostazioni > Continua anche se la banca rifiuta** un ordine non pagato non lo ferma: conta nella spesa massima e lo paghi tu da
   «I miei ordini». Amazon può annullarlo se non lo paghi, e molti rifiuti possono far bloccare la carta. Senza quella casella, se la banca rifiuta, se la conferma non arriva o se Amazon non lo lascia ordinare, si ferma comunque.
3. Scegli la modalità e premi **Avvia**. Per farne partire solo alcuni, a bot fermo premi ▶ sulle loro righe e poi **Avvia i 3 scelti**:
   gli altri prodotti, le liste e i cali di prezzo restano fermi. Per tornare a tutti: **Togli la scelta**, poi **Avvia**.
   - **Prova**: controlla e avvisa soltanto.
   - **Fino alla cassa**: un giro solo, legge il totale e non ordina.
   - **Reale**: compra davvero, **senza altre conferme**, entro la spesa massima impostata in «Limiti».
4. **Controlla ogni**: scegli l'intervallo, da 30 secondi a 24 ore. Si può cambiare anche mentre controlla e vale subito.
   Sotto il minuto Amazon può chiedere più spesso un CAPTCHA.
5. **Priorità** (fino a 2 prodotti): vengono controllati ogni 15 secondi, gli altri con l'intervallo scelto. Aumenta il
   rischio di CAPTCHA: usala per quello che ti interessa davvero. Se Amazon dà errori, il ritmo rallenta da solo.
6. **Ferma** vale tra un controllo e l'altro: un ordine già iniziato viene portato a termine.

In alto un'etichetta dice in che modalità lavora: blu in Prova, verde alla cassa, rosso scuro in Reale. «Deve scendere» è quanto manca
al prezzo a cui comprare: diventa ambra sotto il 10%. Una riga verde è un prezzo che va bene.
Con più di sei prodotti compaiono ricerca, filtro e ordinamento.

Nel radar, più un punto è vicino al centro, più il prodotto è vicino all'acquisto. L'arco esterno è il tempo che manca al
prossimo controllo. Prodotti e limiti si possono cambiare anche mentre controlla: **in modalità reale un prodotto aggiunto
o riattivato viene comprato appena risulta disponibile**.

Il browser degli acquisti è invisibile: si vede solo per l'accesso o quando Amazon chiede la password. Il PC deve restare
acceso, non in sospensione.

L'HUD risponde solo da questo PC. Il vecchio menu testuale c'è ancora: `.venv\Scripts\python.exe acquisti.py`.

**Riordina** riattiva un prodotto già ordinato, senza conferme. Gli ordini precedenti continuano a contare nella
spesa massima.

## Dal telefono

Serve [Tailscale](https://tailscale.com) sul PC e sul telefono, con lo stesso account. Apri una volta **Telefono.cmd**: scrive
l'indirizzo da aprire sul telefono. Da Safari: Condividi > Aggiungi alla schermata Home.

- In basso ci sono Prodotti, Comandi e Registro; stato e **Ferma** restano sempre in alto. Tocca un prodotto per vedere dettagli e pulsanti.
- Entrano solo i telefoni che erano nella tua rete quando hai aperto Telefono.cmd: se lo cambi, riaprilo. Non è visibile da internet.
- **Chi usa il tuo telefono sbloccato può far partire acquisti.**
- Il PC deve restare acceso con PELLAZBOT aperto. Accesso, password e chiavi si impostano solo dal PC.
- Per spegnerlo: `tailscale serve --https=8443 off`.

## Lista dei desideri

È il modo più veloce per seguire tanti articoli: una pagina sola li mostra tutti con il prezzo, invece di aprirli uno per uno.
Su Amazon apri la lista, scegli Invita > Solo visualizzazione, copia il link e incollalo in **Aggiungi**. Fino a 3 liste, 200 articoli l'una.

Nell'HUD ogni lista è chiusa: cliccala per vedere i suoi articoli. Sotto restano i prodotti singoli. Cercando o filtrando si apre da sola.

Per dare **un prezzo diverso a ogni articolo**, in «Compra quando» scegli «Lista: un prezzo diverso per ogni articolo», premi Avvia per farla
leggere, poi apri **Prezzi** accanto alla lista. Un articolo senza prezzo non viene mai comprato, neanche se lo aggiungi dopo. Il pulsante
Prezzi c'è per tutte le liste: un massimo scritto lì vale solo per quell'articolo e resta anche se cambi le regole della lista.

- La lista si legge a ogni giro («Controlla ogni»), senza il tuo account. Se un prezzo rientra nei limiti, si apre la pagina
  dell'articolo e si ricontrolla tutto, venditore compreso, prima di comprare.
- **In modalità Reale ogni articolo che aggiungi alla lista, anche dal telefono, può essere comprato** se rientra nei limiti.
- Ciò che togli dalla lista sparisce da qui dopo tre letture. Ciò che rimuovi da qui non torna, anche se resta nella lista.
- Modificando i limiti della lista cambiano quelli di tutti i suoi articoli non ancora ordinati, tranne i massimi scritti a mano.
- **Acquisti al massimo**: raggiunto il numero, gli altri articoli della lista non si comprano più. Conta gli ordini partiti, anche
  se poi non pagati; per comprarne ancora alza il numero con la matita. Vuoto = conta solo la spesa massima.
- Se più articoli rientrano nei limiti insieme, si parte dal più scontato.
- Se la lista non si legge, i suoi articoli vengono controllati uno per uno, come gli altri.

## Cali di prezzo

Con «Cali di prezzo» scrivi cosa cercare (per esempio `ram ddr5 32gb`), una ricerca per riga, e PELLAZBOT segue da solo circa 300
articoli per ricerca, fino a 10 ricerche, senza aggiungerli uno per uno. Non usa il tuo account.

- Ricorda i prezzi in `dati/prezzi.json`. Il prezzo abituale è quello a cui l'articolo è rimasto per più tempo negli ultimi 90
  giorni, o il «Mediano» indicato da Amazon se è più basso. Il prezzo barrato e lo sconto dichiarato non contano: possono essere gonfiati.
- Con la fascia di prezzo (per esempio da 400 a 800 €) segue solo gli articoli che di solito costano tanto.
- Compra solo se il calo sul prezzo abituale è almeno quello scelto. Un articolo osservato da meno di un giorno viene
  solo segnalato, a meno che Amazon ne indichi il prezzo mediano.
- **Articoli simili**: un articolo appena trovato si confronta con il prezzo di mezzo di quelli che hanno le stesse parole nel titolo
  (almeno 15). Così si notano anche i prezzi già bassi alla prima ricerca. È una stima: scrivi parole precise. All'inizio avvisa
  soltanto, anche in Reale; si può scegliere «Compra».
- Tra due giri di ricerche passano almeno 2 minuti.
- Una volta all'ora legge ogni ricerca per intero; negli altri giri chiede ad Amazon solo gli articoli scesi abbastanza da interessare.
- Prima di comprare riapre la pagina dell'articolo e ricontrolla prezzo, venditore, spedizione e totale. Raggiunto il limite di
  acquisti al giorno, avvisa soltanto.
- Se Amazon chiede una verifica, le ricerche rallentano da sole fino a 30 minuti; gli altri controlli continuano.

### Keepa

Con Keepa PELLAZBOT cerca da solo articoli **venduti da Amazon** il cui prezzo è crollato. Serve un abbonamento a
pagamento a [Keepa](https://keepa.com/api): la chiave si scrive in una finestra di Windows e resta cifrata in `dati/keepa.bin`.

- Il calo si misura sulla media più bassa tra 31 e 90 giorni, non sul prezzo barrato, che può essere gonfiato.
- Keepa segnala soltanto: prima di comprare il prezzo si rilegge su Amazon, con tutti i controlli e i limiti degli altri prodotti.
- In Prova avvisa soltanto, in Reale compra un pezzo. Raggiunto il limite di acquisti al giorno, avvisa soltanto.
- Ogni ricerca costa 5 gettoni: con 1 gettone al minuto cerca ogni 5 minuti, con 20 ogni minuto.
- Le parole cercate sono intere: «ram» non trova «ceramica». Ne basta una nel titolo; quelle escluse hanno la precedenza.
- Keepa non è istantaneo: alcuni errori durano pochi minuti e possono sfuggire. Amazon può annullare un ordine con prezzo sbagliato.

## Corsia veloce

Quando un prodotto torna disponibile ma finisce prima che il bot riesca a prenderlo, spesso ricompare poco dopo. In modalità Reale quel prodotto
passa in corsia veloce: per 20 minuti viene controllato ogni 15 secondi circa, prima degli altri. Vale anche se in una lista un articolo rientra nei limiti.

- Durata: 10, 20 o 30 minuti, oppure spenta, in **Impostazioni > Acquisti**. Al massimo 3 prodotti insieme, i più recenti.
- Se finisce prima della cassa, il bot ti avvisa e continua a provare senza metterlo in pausa. Se Amazon lo mostra disponibile per più della
  durata scelta ma alla cassa risulta sempre finito, i tentativi passano a uno al minuto circa.
- Se non riconosce la pagina della cassa non riprova: l'ordine potrebbe essere partito.

## Ordini e storico dei prezzi

- **Ordini**: ogni acquisto fatto in Reale, con prezzo, secondi ed esito, più il totale del mese. «Segna annullato» cambia solo questi totali: su Amazon
  l'ordine si annulla a mano, e la spesa massima continua a contarlo finché non rimuovi il prodotto.
- **Storico dei prezzi**: clicca sul nome di un prodotto (dal telefono: tocca la riga, poi l'icona del grafico). Parte dal primo controllo.
- Tutto resta sul PC, in `dati/ordini.json` e `dati/storia.json`.

## Altri paesi: Germania, Francia, Spagna, Olanda e Regno Unito

Incolla il link di Amazon.de, .fr, .es, .nl o .co.uk: vale per i prodotti e per le Liste dei desideri. I cali di prezzo cercano solo su Amazon.it.

- **Accesso**: ogni paese vuole il suo. In «Impostazioni» c'è un pulsante «Accedi» per ciascuno: bastano quelli che usi.
  In ognuno controlla indirizzo, pagamento e 1-Click. Se in un paese non sei collegato, si fermano solo i suoi prodotti.
- **Spedizione e IVA**: verso l'Italia la spedizione spesso si paga e alla cassa l'IVA può cambiare. Il bot ordina solo se il totale resta
  entro prezzo più «spedizione massima»: con 0 di solito si ferma.
- **Olanda**: Amazon.nl consegna solo in Olanda e Belgio. Con un indirizzo italiano i suoi prodotti risultano sempre non disponibili.
- **Regno Unito**: i limiti si scrivono in euro. Se Amazon.co.uk mostra sterline le converte con il cambio della Banca Centrale Europea; senza
  un cambio recente non compra. La banca può applicare un cambio un po' diverso. Dogana e IVA si aggiungono alla cassa: contale nella
  «spedizione massima». La prima volta Amazon chiede il codice fiscale per la dogana: il bot apre una finestra e aspetta 10 minuti che lo
  scrivi tu. Non lo salva: lo conserva Amazon per gli ordini dopo. Molti prodotti non vengono spediti in Italia.
- **Stesso articolo in due paesi**: sono due prodotti separati. Se tornano disponibili insieme il bot li compra tutti e due.
- Prima di usare un paese in Reale fai una prova **Fino alla cassa**: le scritte della cassa cambiano da paese a paese.

## Se la banca chiede di approvare

Dopo l'ordine la banca può chiedere una verifica: PELLAZBOT ti avvisa e aspetta 5 minuti. Se la richiesta arriva nell'app della banca basta
approvarla lì. Se vuole un codice, o se la sua pagina risulta bloccata, attiva **Impostazioni > Mostra la finestra durante gli acquisti**: il bot
riapre il prodotto in una finestra normale di Edge, compra lì e puoi completare tu. Ogni acquisto parte qualche secondo più tardi.

## Accesso automatico

Amazon non scollega l'account, ma alla cassa richiede la password se l'ultima volta è passato troppo tempo. Con «Accesso
automatico» la salvi in una finestra di Windows e PELLAZBOT la scrive da solo quando serve, solo nella pagina di accesso di
Amazon (.it, .de, .fr, .es, .nl e .co.uk). È cifrata da Windows in `dati/accesso.bin` e si apre solo con il tuo utente su questo PC; «Dimentica password» la
cancella. Se è sbagliata fa un solo tentativo. CAPTCHA e codici restano a te.

Appena la salvi, a bot fermo, PELLAZBOT la prova su Amazon e ti dice se è giusta; puoi rifarlo con «Prova password». Se accedi di nuovo ad Amazon dalle
Impostazioni ti chiede se l'account è lo stesso: finché non rispondi non usa la password salvata. La passkey non può usarla al posto tuo.

## Notifiche: Telegram e Discord

Appena l'ordine è confermato, o la banca rifiuta il pagamento, arriva un messaggio sui canali accesi. Se dopo 10 secondi non
c'è nessuna conferma, arriva comunque un avviso. Si collegano da «Impostazioni»; si possono usare anche insieme.

- **Telegram**: apri @BotFather, scrivi `/newbot`, copia il token e incollalo nella finestra di Windows. Poi premi Avvia nella
  chat del tuo bot: il codice nel messaggio dimostra che sei tu.
- **Discord**: nel tuo server apri Modifica canale > Integrazioni > Webhook > Nuovo webhook > Copia URL, e incollalo.

Token e webhook restano cifrati in `dati`. Se sul PC c'è Jarvis e non colleghi un altro bot, Telegram usa quello di Jarvis
(variabile `TELEGRAM_BOT_TOKEN` e `.jarvis-hud\telegram.json`), senza copiarlo né modificarlo.

## Quando non compra

- Amazon segnala un ordine recente identico: non ne fa un secondo;
- prezzo, venditore o totale alla cassa fuori dai limiti, oppure non leggibili;
- spedizione oltre il massimo che hai accettato (si cambia con «Modifica»);
- usato, preordini, «Iscriviti e Risparmia», 1-Click attivo;
- pagina della cassa diversa dal previsto: salva foto e struttura in `dati/ultima_cassa.png` e `.json`;
- carrello non vuoto, quando la pagina non ha «Acquista ora»;
- pagine con solo «Visualizza tutte le opzioni di acquisto»: lo scrive nel registro, ma non sceglie tra quelle offerte;
- prodotto già ordinato o con esito incerto (`da_verificare`, `non_pagato`, `in_corso`): non riprova mai da solo.

Se Amazon chiede password, CAPTCHA o codice, apre una finestra visibile e aspetta 10 minuti che lo completi tu, poi
continua (in modalità reale ti manda anche una notifica). Se non lo completi, si ferma. Salva la password solo se
accendi l'accesso automatico.

## Rischi

Le condizioni d'uso di Amazon limitano gli strumenti automatici: l'account può essere limitato o chiuso.
Se Amazon cambia le pagine, il programma può smettere di funzionare.

## File

- `dati/prodotti.json`: lista e limiti (`intervallo` in secondi, minimo 30).
- `dati/registro.log`: cosa ha fatto.
- `dati/browser/`: il tuo accesso ad Amazon. **Non condividere la cartella `dati`**: la foto della cassa può contenere il tuo indirizzo.
- `acquisti.py` motore, `ricerche.py` e `keepa.py` cali di prezzo, `hud.py` e `hud.html` interfaccia.

# Lagsubstrat — saldoboken legala dokument

Källa: lagen.nu API (/api/v1/document → lagennu_bfl.json, lagennu_avl.json).
Verbatim-citat för slutrevision av integritetspolicy + villkor.

## Bokföringslag (1999:1078)

### 7 kap. 2 § — bevarandetid och förvaringsplats (bakom "sju år" + "i Sverige")

De pappershandlingar och elektroniska handlingar som används för att bevara räkenskapsinformation ska vara varaktiga och lätt åtkomliga. De ska bevaras fram till och med det sjunde året efter utgången av det kalenderår då räkenskapsåret avslutades (bevarandetid). De ska förvaras i Sverige, i ett ordnat skick och på ett betryggande och överskådligt sätt.

Den utrustning och de system som behövs för att presentera räkenskapsinformationen i en pappershandling ska hållas tillgängliga i Sverige under hela bevarandetiden. Lag (2024:342).

### 7 kap. 7 § — förstörelse före bevarandetiden kräver Skatteverkets tillstånd

Om det finns särskilda skäl, får Skatteverket i enskilda fall tillåta att pappershandlingar och elektroniska handlingar som används för att bevara räkenskapsinformation förstörs före utgången av bevarandetiden.

Tillstånd enligt första stycket ges av Finansinspektionen när det gäller företag som står under inspektionens tillsyn.

Även om ett tillstånd har meddelats, får pappershandlingar och elektroniska handlingar som används för att bevara information som omfattas av lagen (2005:590) om insyn i vissa finansiella förbindelser m.m. inte förstöras förrän tidigast fem år efter utgången av det kalenderår då räkenskapsåret avslutades. Handlingarna får dock förstöras om informationen bevaras på annat sätt. Lag (2024:342).

### 5 kap. 9 § — rättelse av verifikation (bakom motverifikat-designen; jfr 5 kap 5 § om rättelseposter)

Om en verifikation rättas, skall det anges när rättelsen har skett och vem som har gjort den.

### 5 kap. 2 § — bokföringstid (kontext för immutabilitet + rättelse)

Kontanta in- och utbetalningar ska bokföras senast påföljande arbetsdag. Andra affärshändelser ska bokföras så snart det kan ske.

Affärshändelserna får bokföras senare än som anges i första stycket, om det finns skäl för det och det är förenligt med god redovisningssed.

Ett företag vars årliga nettoomsättning normalt uppgår till högst tre miljoner kronor får dröja med att bokföra affärshändelserna tills betalning sker. Vid räkenskapsårets utgång ska dock samtliga då obetalda fordringar och skulder bokföras.

Tredje stycket gäller inte företag som omfattas av lagen (1995:1559) om årsredovisning i kreditinstitut och värdepappersbolag eller lagen (1995:1560) om årsredovisning i försäkringsföretag. Inte heller gäller tredje stycket finansiella holdingföretag som ska upprätta koncernredovisning enligt någon av de nämnda lagarna. Lag (2010:1514).

## Avtalslag (1915:218)

### 36 § — oskäliga avtalsvillkor (gäller även oss: våra egna villkor kan jämkas av domstol)

Avtalsvillkor får jämkas eller lämnas utan avseende, om villkoret är oskäligt med hänsyn till avtalets innehåll, omständigheterna vid avtalets tillkomst, senare inträffade förhållanden och omständigheterna i övrigt. Har villkoret sådan betydelse för avtalet att det icke skäligen kan krävas att detta i övrigt skall gälla med oförändrat innehåll, får avtalet jämkas även i annat hänseende eller i sin helhet lämnas utan avseende.

Vid prövning enligt första stycket skall särskild hänsyn tagas till behovet av skydd för den som i egenskap av konsument eller eljest intager en underlägsen ställning i avtalsförhållandet.

Första och andra styckena äga motsvarande tillämpning i fråga om villkor vid annan rättshandling än avtal.

I fråga om jämkning av vissa avtalsvillkor i konsumentförhållanden gäller dessutom 11 § lagen (1994:1512) om avtalsvillkor i konsumentförhållanden. Lag (1994:1513).

### 39 § — skäligt innehåll / ensidiga ändringar

Är enligt denna lag giltigheten av avtal eller annan rättshandling beroende därav att den, gentemot vilken rättshandlingen företogs, icke ägde eller bort äga vetskap om visst förhållande eller eljest var i god tro, skall hänsyn tagas till vad han insåg eller bort inse vid den tidpunkt, då rättshandlingen blev honom kunnig. Dock må, där särskilda omständigheter sådant föranleda, hänsyn jämväl tagas till den insikt han vunnit eller bort vinna efter nämnda tidpunkt, men innan rättshandlingen inverkat bestämmande på hans handlingssätt.

## Anmärkningar för revision

1. "Spärrat räkenskapsår" förekommer INTE i BFL:s lydelse — det är praxis/
   god redovisningssed. Referera i stället till BFL 5 kap 9 § (rättelse via
   rättelsepost = motverifikat) och 7 kap 2 § (bevarandetid).
   → Saldobokens SparratAr-dokstring ("bokföringslagen 4 §") är felaktig.
2. BFL 7 kap 2 §: bokföringsmaterial ska förvaras i Sverige — stödjer
   integritetspolicyns "lämnar inte EU" (bokföringsdata), tillsammans med
   Cloudflare-undantaget (trafikdata).
3. AvL 36 § är tveeggat svärd: skyddar våra beta-användare mot oskäliga
   villkor från oss. Därför ska våra villkor vara rena (de är det).

# eVodnik Local pro Home Assistant

[![Validate](https://github.com/AidenShaw2020/evodnik_ha/actions/workflows/validate.yml/badge.svg)](https://github.com/AidenShaw2020/evodnik_ha/actions/workflows/validate.yml)

Neoficiální lokální integrace zařízení **eVodnik** pro Home Assistant. Projekt se
skládá ze dvou částí:

- **eVodnik Gateway 0.4.7** – Home Assistant add-on, který přijímá TCP spojení
  zařízení, lokálně dekóduje telemetrii a volitelně transparentně předává provoz
  do oficiálního cloudu;
- **eVodnik Local 0.2.11** – vlastní integrace Home Assistantu instalovaná přes
  HACS, která z gateway vytváří entity, kalendáře a ovládací prvky.

> [!WARNING]
> Projekt není oficiálním produktem společnosti Unisavers. Ovládá ventil hlavního
> přívodu vody. Před použitím vzdáleného ovládání ověřte fyzickou funkci ventilu,
> zachovejte možnost ručního zásahu a nejprve testujte pod dohledem.

## Funkce

- lokální stav ventilu, režimu, důvodu uzavření a připojení;
- lokální přepnutí automatického, trvale otevřeného a trvale zavřeného režimu;
- schválení znovuotevření po ochranném uzavření včetně bezpečnostního odpočtu;
- nastavování denních a časových limitů;
- kalendáře vyšší spotřeby, dovolené, simulačního režimu a týdenních plánů;
- přímý odkaz z karty zařízení do panelu Kalendář;
- nastavení vybraných pokročilých parametrů;
- perzistentní kumulativní čítač vody vhodný pro dlouhodobé statistiky HA;
- více eVodniků na jedné gateway;
- volitelná transparentní proxy do `servis.evodnik.cz:10062`.

## Architektura

```text
eVodnik ──TCP/10062──> eVodnik Gateway add-on ──volitelně──> oficiální cloud
                              │
                       interní API/10063
                              │
                       eVodnik Local (HA)
```

Port interního API `10063` se nepublikuje do LAN. Integrace gateway automaticky
najde v privátní síti add-onů; nevyplňuje se IP adresa ani API token.

## Požadavky

- Home Assistant OS nebo Supervised s podporou add-onů;
- HACS pro pohodlnou instalaci integrace;
- možnost nastavit v eVodniku adresu cílového TCP serveru;
- firewallové pravidlo dovolující eVodniku navázat TCP spojení na Home Assistant
  na portu `10062`.

## Instalace add-onu přes Add-on Store

1. V Home Assistantu otevřete **Nastavení → Doplňky → Obchod s doplňky**.
2. V menu **⋮ → Repozitáře** přidejte:

   ```text
   https://github.com/AidenShaw2020/evodnik_ha
   ```

3. Obnovte stránku, otevřete **eVodnik Gateway** a zvolte **Instalovat**.
4. Na záložce konfigurace ponechte pro první spuštění cloudovou proxy zapnutou:

   ```yaml
   cloud_enabled: true
   cloud_host: servis.evodnik.cz
   cloud_port: 10062
   control_enabled: true
   experimental_writes: true
   ```

5. Add-on spusťte a zapněte **Spouštět při startu** a **Watchdog**.
6. V logu ověřte řádek `Gateway listening on TCP 10062`.

## Síť a nastavení eVodniku

1. Povolte pouze IP adrese eVodniku přístup na IP Home Assistantu, TCP port
   `10062`. Ostatní přístup ze zařízení do interní sítě není potřeba.
2. Ve webovém rozhraní eVodniku nastavte:

   - režim: `TCP client`,
   - server: IP adresa Home Assistantu,
   - port: `10062`.

3. Po požadovaném restartu zařízení zkontrolujte v logu gateway události
   `device_connected` a `upstream_connected`.

Původní cílový server je `servis.evodnik.cz:10062`. Tuto hodnotu si poznamenejte
pro možnost návratu bez gateway.

## Instalace integrace přes HACS

1. Otevřete **HACS → Integrace**.
2. V menu **⋮ → Vlastní repozitáře** přidejte:

   ```text
   https://github.com/AidenShaw2020/evodnik_ha
   ```

   Kategorie: **Integration**.

3. Vyhledejte **eVodnik Local**, stáhněte jej a restartujte Home Assistant.
4. Otevřete **Nastavení → Zařízení a služby → Přidat integraci** a vyberte
   **eVodnik Local**.

[![Otevřít repozitář v HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=AidenShaw2020&repository=evodnik_ha&category=integration)

## Ruční instalace

Hotové archivy jsou v adresáři [`dist`](dist/):

- `evodnik_gateway_addon_0.4.7.zip` – add-on pro ruční instalaci;
- `evodnik_local_ha_0.2.11.zip` – integrace pro rozbalení do `/config`.

Kontrolní součty jsou v [`dist/SHA256SUMS.txt`](dist/SHA256SUMS.txt).

Po ruční instalaci integrace vždy restartujte celý Home Assistant.

## Kumulativní spotřeba vody

Surová hodnota zařízení je checkpoint jednoho probíhajícího odběru a může se
vracet k nule. Gateway proto vytváří samostatnou entitu **Kumulativní spotřeba
vody** se stavovou třídou `total_increasing`:

- rostoucí checkpoint přičte pouze rozdíl;
- nižší checkpoint se považuje za nový odběr;
- stejné nebo znovu stažené záznamy se nepřičtou;
- stav a identifikátory záznamů se ukládají atomicky pro každý eVodnik zvlášť;
- při prvním spuštění se gateway pokusí obnovit hodnotu z uchovaných logů.

Do vodního přehledu Home Assistantu přidejte právě tuto kumulativní entitu,
nikoliv diagnostickou „Poslední kontrolní hodnotu spotřeby“.

## Data, záloha a diagnostika

Gateway ukládá provoz a perzistentní stav do svého adresáře `addon_config`:

```text
traffic.jsonl
traffic.jsonl.1
devices/<device_id>/shadow_state.json
devices/<device_id>/consumption_state.json
```

Tyto soubory jsou součástí zálohy add-onu. Při hlášení chyby přiložte relevantní
část logu, ale před zveřejněním zkontrolujte IP adresy a další soukromé údaje.

## Aktualizace a návrat

- Add-on se aktualizuje přes Add-on Store.
- Integrace se aktualizuje přes HACS.
- Před aktualizací doporučujeme vytvořit zálohu Home Assistantu.
- Pro návrat bez projektu nastavte v eVodniku opět oficiální server
  `servis.evodnik.cz:10062`.

## Vývoj a ověření

```powershell
python -m unittest discover -s evodnik_gateway/tests -v
python -m unittest discover -s tests -v
python -m compileall -q custom_components
```

Aktuální vydání prochází 23 testy gateway a 7 testy integrace.

## Licence a značky

Zdrojový kód je poskytován pod licencí MIT. Název a grafické podklady eVodnik
patří příslušným vlastníkům. Ikona a logo pocházejí z
[Home Assistant Brands PR #8682](https://github.com/home-assistant/brands/pull/8682).

## Kontrola distribuce

Pro instalaci ze zdrojů je kopie MIT přímo v obou komponentách. Dockerfile
v aktuální větvi ji přidává do `/usr/share/licenses/evodnik_gateway/LICENSE`.
Historické ZIPy mají licenci v instalační složce. Dřívější Dockerfile ji do
obrazu nekopírují.

Po přidání ZIPů do `dist/` spusťte `python package_dist.py --update` a poté
`python package_dist.py`. Při změně licence aktualizujte také její kopie
v obou komponentách. Grafika má samostatné podmínky.

# Changelog

## eVodnik Local 0.2.11 / Gateway 0.4.7

- Gateway po lokálním povelu aktivně čte krátký stav zařízení, takže skutečné
  dokončení pohybu ventilu už není závislé na přibližně minutovém dotazu cloudu.
- Návrat z režimu Trvale zavřená voda a režim Trvale otevřená voda založí
  60sekundový odpočet ihned po potvrzení povelu zařízením.
- Čas očekávaného otevření zůstane viditelný až do skutečného potvrzení otevřené
  polohy, a to i pokud se ventil o několik sekund opozdí.
- Stejné rychlé sledování se aktivuje i pro povely zachycené z oficiálního cloudu
  a integrace přebírá nové odpovědi gateway každé 2 sekundy.
- Nové TCP spojení stejného zařízení bezpečně nahradí starou mrtvou relaci, takže
  gateway už nezůstane ve smyčce `another_device_is_active`.

## eVodnik Local 0.2.10 / Gateway 0.4.6

- Odkaz `Navštívit` používá skutečnou interní URL aktuální instance Home
  Assistantu a na webu nyní otevře přímo panel Kalendář místo výchozího
  dashboardu.

## eVodnik Local 0.2.9 / Gateway 0.4.6

- Odkaz `Navštívit` na kartě zařízení vede přímo do interního panelu Kalendář
  Home Assistantu.
- Simulační režim je nově editovatelný kalendář. Vytvoření události jej okamžitě
  aktivuje do času konce; smazání události jej ukončí.
- Původní samostatná `datetime` entita simulačního režimu se při migraci odstraní.

## eVodnik Local 0.2.8 / Gateway 0.4.6

- Týdenní plány a dočasné režimy mají nové jednoznačné identity skutečných
  `calendar.*` entit, takže Home Assistant aktivuje panel Kalendář.
- Staré osiřelé read-only senzory `Plán ...` se při načtení integrace bezpečně
  odstraní a existující kalendáře se migrují bez ztráty nastavení.
- Kalendáře Vyšší spotřeba a Jedete na dovolenou podporují vytváření, úpravu a
  mazání intervalů z rozhraní Home Assistantu.

## eVodnik Local 0.2.7 / Gateway 0.4.6

- Opraveno předčasné mazání právě vytvářených kalendářových entit.
- Integrace při chybějící konfiguraci vyžádá jednorázový read-only
  snapshot přímo ze zařízení.
- Gateway umí načíst a perzistentně uložit hlavní konfiguraci,
  intervaly dočasných režimů a týdenní plány bez závislosti na cloudovém
  zápisu.

## eVodnik Local 0.2.6 / Gateway 0.4.5

- Opravena automatická detekce Gateway doplňku instalovaného z GitHub
  repozitáře. Integrace nyní podporuje interní DNS jména Supervisoru s
  hash prefixem i původní lokální instalaci.

## eVodnik Local 0.2.5 / Gateway 0.4.5

- Keep calendars available when a persisted schedule contains an erased or
  partially captured slot.
- Decode the main configuration directly from the raw register as a fallback,
  restoring experimental and daily-limit values from older gateway shadows.
- Remove enabled orphaned development entities after all platforms load while
  retaining every intentionally disabled entity and its customizations.
- Merge missing legacy configuration and schedule records into an existing
  per-device shadow without overwriting newer local records.

## eVodnik Local 0.2.4 / Gateway 0.4.4

- Initial public combined Add-on Store and HACS distribution.
- Transparent optional official-cloud proxy and internal-only HA API.
- Local telemetry, valve/mode controls, schedules and temporary modes.
- Immediate acknowledged mode state and reopen countdown.
- Persistent deduplicated cumulative water-consumption counter.
- Official brand assets from Home Assistant Brands PR #8682.

# Local dashboard

Run from a source checkout:

```sh
uv sync --python 3.12
uv run crew-unified dashboard
```

For an installed package, run `crew-unified dashboard`. The local address defaults
to 127.0.0.1:17840. Only loopback is supported. `--port` chooses another local port;
`--no-open` prints the local address and an owner-only startup file path without
printing an access credential. `--home` selects a separate Crew home for testing.

## Connect and select

1. Add a connection and choose OpenAI, Anthropic or Google.
2. For CLI login, use your existing login or explicitly open the official sign-in
   terminal. Opening the terminal does not prove successful login or entitlement.
3. For API access, enter the exact model ID and an existing key. Keys are written
   directly into Crew Vault through the installed Crew Python environment. Leave
   the key blank only when Crew already has the credential configured.
4. Select a saved model, preview the proposed Crew fields and explicitly apply.

Saving/selecting a dashboard profile does not silently change Crew. Applying
updates only model, model catalog and vault references in an already configured
Unified installation. Existing sessions may retain their selected model. Crew's
own locked updater preserves unrelated settings, writes a private backup and
refuses if settings changed after preview or a controlled local overlay conflicts.
No restart or inference request is performed by Apply.

## Crew detection

The dashboard uses the source environment named by Crew's `live_target.json`.
Alternatively select a normal patched Crew interpreter explicitly:

```sh
KIRO_UNIFIED_CREW_PYTHON=/absolute/path/to/KiroCrew/.venv/bin/python crew-unified dashboard
```

Missing/unpatched Crew shows a setup requirement. It does not pretend an
integration was installed. Follow integrations/kiro-crew/README.md first.

## Local security and storage

Profiles, backups and the private startup HTML live under
`KIROCREW_HOME/auth-store-staging/crew-unified-dashboard` with owner-only directory
and file permissions. The existing Crew credential mask hides this area from
agent tools. Provider key values are never returned to browser API responses and
are never saved in browser storage. Removing a dashboard connection leaves Crew
settings and vault items intact.

The owner startup file provides a one-time bootstrap; the URL fragment is cleared
before asynchronous work. The resulting dashboard session token is stored only
in this tab's origin-scoped sessionStorage and sent explicitly as a Bearer header.
Cookies are neither used nor issued, so another loopback port receives no dashboard
credential. The HTML contains no session/CSRF value; Host, Origin, CSRF and a strict
content policy remain enforced. Do not share the private startup file.

A normal reload preserves the tab session. If session storage is disabled or
cleared, restart the dashboard and open its newly issued private startup file.
The service is not designed for remote exposure.

## Evidence and limits

Overview, Connections, Models and Diagnostics were exercised in a real browser at
1440px and 390px using temporary profiles and a synthetic bridge. Add/edit/select,
preview/apply, diagnostics, blank optional names, escaped labels, owner bootstrap,
reload and cross-port storage isolation were checked. A separate Chrome test
checks the actual CLI startup-file redirect because Aside disallows file URLs.

The installed Crew environment was detected read-only. Real sign-in, API billing
and live user configuration changes were not run during dashboard QA. Automated
backend tests cover write-only key transport, the real updater API shape and
concurrent configuration/overlay refusal. The complete fresh desktop installation
and per-provider live acceptance remain separate release work.

For native Windows installation, terminal login and platform isolation limits,
see [Windows](windows.md).

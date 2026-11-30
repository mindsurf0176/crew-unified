# Antigravity account connections

Antigravity App/CLI sign-in is separate from legacy Gemini CLI OAuth and from an
API-key Gemini connection. Crew Unified never exports a subscription token or
silently substitutes paid API inference for that login.

The installed official `agy 1.4.6` CLI can list available models through its
existing login. The read-only catalog check returned Gemini 4 Hydrogen, Gemini
3.8 Flash, Claude and GPT-OSS slugs. That proves catalog access only; no model
request, account tier or full Crew integration was verified by this check.

```sh
python -m kiro_unified.antigravity
python -m kiro_unified.antigravity --models
```

The first command probes only local CLI version. `--models` explicitly requests
the official model catalog, prints valid model slugs and omits raw identity,
authentication URLs and error output. Both keep `ready: false` while the required
inference-only boundary is unverified.

## Consumer subscription policy

The [official FAQ](https://antigravity.google/docs/faq/) states that consumer
plans do not support third-party coding-agent wrappers, including wrapping the
CLI's headless mode. This product does not activate a subscription provider route.
Official API connections remain separate and require their own explicit setup;
no token extraction, IDE impersonation, account rotation or API fallback is used.

Model catalogs and ACP session creation do not establish inference access. A
service-disabled warning returned as assistant text must be treated as a failed
request, even when the protocol reports an ordinary end-of-turn. Activity can
record the fixed `account_disabled` diagnostic without registering a selectable
provider or retaining the warning body. Unknown latency/usage remains unknown.

## Technical isolation findings

The subsequently inspected CLI 1.5.20 exposes ACP session metadata named
`disableBuiltInTools`. Static analysis found that the selected custom-agent path
sets a code-search disable flag; this is not proof of a complete empty native
registry. The metadata can be ignored when no custom agent is selected. Likewise,
`--settings` does not provide independent hook/MCP/plugin exclusion. These flags
must not be advertised as a verified inference-only transport.

## Earlier CLI and SDK investigation

The [official CLI headless interface](https://antigravity.google/docs/cli/headless)
uses cached credentials and can return structured JSON. Its installed flags do
not offer this project's complete empty-tool, no-hook and no-MCP ceiling.
Plan mode, a natural-language instruction or an approval policy does not remove
native read tools. Custom agent `tools: []` is not enough to establish global
hook/plugin/MCP isolation: [CLI configuration](https://antigravity.google/docs/settings/)
loads hooks and servers from independent global files.

The [SDK tools API](https://antigravity.google/docs/sdk/tools) can explicitly
filter tools. However, the documented programmatic authentication modes and the
reviewed [SDK source](https://github.com/google-antigravity/antigravity-sdk-python/blob/97c5c53d0741c601ea8c2401497cad3b5ee8dc98/google/antigravity/connections/local/local_connection_config.py)
configure Gemini API or Vertex endpoints. Its model converter rejects unknown
endpoint types. This is not a verified path for the user's signed-in personal
subscription, despite the general unified-sign-in description on the
[authentication page](https://antigravity.google/docs/install/).

A final read-only isolation check ran `agy models` with a fresh private HOME
and XDG config/data/cache directories, no API-key variables, closed stdin and
a disabled browser command. It exited with code 1 and returned no usable model
catalog. Normal-home catalog access therefore does not establish that credentials
remain usable after isolating all global customizations. No inference or
credential migration was attempted.

Any future adapter needs explicit provider support for this use, a documented
subscription-authenticated inference-only interface, complete tool/hook/MCP
exclusion and real request/cancellation proof.
Until then, detection/catalog checks are available and subscription inference
refuses before sending a prompt. Explicit Gemini API connections remain separate.

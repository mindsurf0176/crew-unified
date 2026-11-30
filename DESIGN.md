# Crew Unified dashboard

## Brief and build target

Build a local web dashboard for Crew users to connect a provider and choose a model
without rewriting agent settings. User requested OpenCodex as the concrete visual
and product reference, plus a GitHub Star button; direct build is authorized.

Primary visual reference: OpenCodex dark dashboard, observed from upstream
assets/dashboard.png. Preserve its graphite canvas, stable left navigation,
compact operational typography, restrained borders and status-driven content.
Secondary reference: OpenCodex provider/connect flow documented at
https://opencodex.me/guides/web-dashboard/. Borrow progressive setup and explicit
connection state. Primer button guidance at
https://primer.style/product/components/button/ supplies action hierarchy and focus.
Refero bundled typography/craft-details supply form labeling and responsive rules.

## Reference lock

A precise dark work tool. Sidebar232px; main content max1160px with32px desktop
padding. No marketing hero, fake usage charts, decorative gradients, glass or
placeholder metrics. The memorable detail is a small real selected-route path:
model connection -> shared Kiro policy -> Crew tools. No bitmap media is needed;
use original inline SVG line icons and a simple original connected-node mark.

## Tokens and roles

- Canvas #0b0e13; sidebar #10141b; surface #141a22; raised #19212b.
- Border #293340; primary text #eef2f7; secondary #a7b3c4; muted #7f8da1.
- Mint #8de4bd means locally configured/selected route only; it never means live auth.
- Amber #f0c36b means action needed; red #f08087 means a failed action.
- Primary button light #eef2f7 with dark text; secondary outlined. One primary
  action per panel. GitHub Star is an outlined secondary link, not a primary setup CTA.
- System sans font,400/500/600; monospace only for model IDs and commands.
- Text12/13/14/16/24/30px; line-height1.45. Radius8px controls,12px major surfaces.
- Motion120–160ms opacity/transform only; honor reduced motion.
- All interactive focus-visible rings2px, buttons minimum40px, form labels explicit.

## Screens and state

Navigation: Overview, Connections, Models, Diagnostics. Use hash routes and actual
semantic links. A footer shows version and local-only operation; top bar has docs
and Star on GitHub links to the real public repository.

Overview: selected connection, real local prerequisite status, configured connection
rows, next setup action, policy path. No invented sessions/token/success counters.
Connections: saved connections, Add connection form/dialog. Provider first, then
Login/API mode, model and optional label. Login opens an explicit official terminal
flow or offers a copyable official command; never report login success from opening
it. API keys are write-only and not returned in state or stored by browser storage.
Models: choose a configured route/model, save selection, preview Crew changes and
explicitly apply. Distinguish saved local profile from applied Crew settings.
Diagnostics: run read-only local checks; surface unknown live auth truthfully.

Every screen needs loading, empty, error and success states. Disable duplicate
submissions; expose inline errors and aria-live status. Dialogs must support Escape,
focus management and returning focus. Mobile collapses sidebar to a real navigation
menu or horizontal tabs; no horizontal overflow at390px.

## Copy and truth

English public product UI, short concrete wording. Use “Local checks passed”,
“Needs setup” and “Live auth not checked”, not “Connected” for CLI presence alone.
An unpatched or missing Crew installation must not look integrated. No paid test,
new credential provisioning or silent fallback occurs on page load.

## Decision ledger

| Decision | Source | Reason |
| --- | --- | --- |
| Graphite sidebar/workspace | OpenCodex dark dashboard | Familiar developer control surface |
| Provider-first setup | OpenCodex connect/provider flow + user | Reduce configuration knowledge required |
| Actual selected route diagram | Shared-runtime product contract | Explain the stable policy boundary |
| White primary / mint status | Primary reference status role + Primer hierarchy | Keep action and connection state distinct |
| Star as external secondary link | User request + GitHub interaction | Human decides and performs the star |
| Compact neutral type, visible labels/focus | Refero craft references | Scannable and keyboard usable |

## Validation

Capture desktop1440 and mobile390 screenshots, compare to this lock, and exercise
add/edit/select/diagnose/preview/apply errors with synthetic temporary profiles.
Synthetic browser QA must not mutate the working Crew account/config or run actual auth.
Explicitly requested live acceptance uses bounded requests and isolated workspaces.

## Connection acceptance and activity extension

Keep the existing reference lock. The first-connection checklist borrows the
progressive flow from the OpenCodex setup reference; it reflects saved, tested,
prepared and applied state independently. Test is an explicit per-connection action
with a one-request allowance/credit notice. The Activity view uses a semantic table
and actual local metadata, following the operational density of the reference's
request log. Tokens remain unavailable when the provider does not report them; no
cost is invented. Mint can mark an observed successful test with its timestamp.

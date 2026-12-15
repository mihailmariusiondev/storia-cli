# Coverage: Storia.ro site features and their CLI commands

Evidence: the site's own Next.js route table (`_buildManifest.js`, build seen 2026-12-15) lists every page the site has;
each public page was then read once, paced, with the CLI's identity and robots.txt rules. Storia is a logged-in
product for sellers and agencies, and its login is not reachable without a browser, so the account pages have no
session and no test account. Statuses: **done** (before this audit), **added** (this audit, read live through a scratch
copy of the working tree), **needs test account** (account pages: nothing was read or sent), **impossible**,
**out of scope**.

| Site page (route) | Command | Status |
|---|---|---|
| Search results (`/rezultate/...`) with filters, sort, pages | `search` | done |
| One listing (`/oferta/[id]`) | `detail` | done |
| Local price history, snapshots, differences | `snapshot`, `diff`, `history` | done |
| Page payload by path | `raw` | done |
| Agency list by county or town (`/companii/agentii/lista/...`) | `agencies` | added |
| One agency, with its listings (`/companii/agentii/[slug]`) | `agency` | added |
| Developer list (`/companii/dezvoltatori/lista/...`) | `developers` | added |
| One developer, with listings and projects (`/companii/dezvoltatori/[slug]`, `/shop/[slug]` redirects here) | `developer` | added |
| New-build development (`/ansamblu/[id]`) | `project` | added |
| Promoted developments page (`/investitii`) | | out of scope (a promotion carousel; `developers` and `project` reach the same pages) |
| Map search UI (`/cautare/...`) | | out of scope (an alternate search page, not read; `search` covers the same listings) |
| City landing pages (`/imobiliare/[id]`), promoted results, site map, pricing, info, blog | | out of scope (marketing and navigation pages) |
| Property valuation tool (`/evalueaza-proprietatea`) | | impossible (runs on `/api/query`, which robots.txt disallows) |
| Saved ads, saved searches, saved reports (`/salvat/...`) | | needs test account |
| My listings by status, edit, promote, renew (`/contul-meu`, `/administreaza/...`) | | needs test account |
| Post a new listing or development (`/anunt-nou`, `/administreaza/anunt-nou`, `/administreaza/ansamblu-nou`) | | needs test account |
| Messages (`/contul-meu/mesaje`) | | needs test account |
| Performance and conversion statistics (`/contul-meu/performanta/...`) | | needs test account |
| Payments, invoices, balance (`/contul-meu/plati/...`, `/business/plati/...`) | | needs test account |
| Account settings, billing details, login data, integrations, e-mail notifications (`/contul-meu/setari/...`) | | needs test account |
| My valuations (`/contul-meu/evaluari/...`), call tracking, rejected changes | | needs test account |
| E-mail subscription links (`/abonament/...`) | | out of scope (one-time links sent by e-mail) |
| Company registration (`/inregistrarea-companiei/...`) | | impossible (a business signup with identity checks) |

<!-- counts:start -->
Rows: 23. Done before the audit 4, added 5, needs test account 8, impossible 2, out of scope 4. Each row can cover several routes.
<!-- counts:end -->

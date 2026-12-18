# speed-audit

Finds what slows a Shopify storefront down and who put it there. Apps are the usual cause, and an uninstalled app often leaves its script behind. Standard library only.

## Usage

```sh
python speed_audit.py https://your-store.com
python speed_audit.py https://your-store.com --page /pages/about --resources resources.csv
```

By default it audits the home page, `/collections/all` and one product. For each page it measures every script and stylesheet: the bytes sent over the wire (gzip, as a browser receives them) and the size unpacked. It then groups them by source, heaviest first:

```
https://www.example.com/
  HTML 166 KB in 0.4s, 26 scripts, 3 stylesheets, 32 images
     487 KB   1 files  third-party: googletagmanager.com
     276 KB   2 files  third-party: cdn.personalize.example
     115 KB   5 files  theme
      80 KB  10 files  shopify
      63 KB   1 files  scripttag: widgets.popup-app.example
      14 KB   1 files  app-embed: product-reviews
  warning: js_heavy: 26 scripts, 1,100 KB over the wire
  warning: render_blocking_script: https://cdn.personalize.example/api.js (third-party) in <head> without async or defer: the page waits for it
```

| Source | Meaning |
| --- | --- |
| `theme` | The theme's own assets |
| `shopify` | Shopify platform scripts (checkout buttons, analytics, consent) |
| `app-embed: name` | Theme app extensions, named from their folder on Shopify's CDN |
| `app-proxy` | Scripts served through an app proxy (`/apps/...`) |
| `scripttag: host` | Scripts an app injected with the ScriptTag API, read from Shopify's `asyncLoad` list. They load on every page until the app removes them |
| `third-party: host` | Everything else: tag managers, pixels, chat, reviews widgets |

| Option | Meaning |
| --- | --- |
| `--page PATH` | Extra page to audit; repeat for more |
| `--only` | Audit only the `--page` pages |
| `--out FILE` | Findings CSV (default `speed-report.csv`) |
| `--resources FILE` | Every script and stylesheet with source, status, transfer and unpacked size, render-blocking flag |
| `--timeout S` | Seconds per request (default 20) |

## Findings

| Issue | Level | When |
| --- | --- | --- |
| `dead_app_script` | error | An app or third-party script returns 404 or fails: left by an uninstalled app, and still costs a request on every page |
| `render_blocking_script` | warning | A script in `<head>` without `async`, `defer` or `type="module"` |
| `render_blocking_css` | warning | A third-party stylesheet in `<head>` |
| `duplicate_library` | warning | jQuery, Swiper, Slick, Lodash and others loaded more than once |
| `lcp_image_lazy` | warning | The first content image (first in `<main>`, outside header, nav and logos) has `loading="lazy"`, which delays Largest Contentful Paint |
| `images_missing_dimensions` | warning | Images without `width` and `height` cause layout shift (CLS) |
| `js_heavy` | warning | More than 800 KB of scripts over the wire on one page |
| `html_heavy` | warning | HTML over 150 KB over the wire, with how much is inline script |
| `many_third_parties` | warning | More than 10 third-party hosts on one page |

This is a static audit: it reads what the page asks for, not what runs after scripts load (tag managers add more). For field data, use PageSpeed Insights or Shopify's Web performance report next to it.

## Tests

```sh
python -m unittest discover -s tests
```

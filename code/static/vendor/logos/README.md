# Provider logos

Official, **unmodified** SVG files, shown next to the gateway controller the dashboard detects
(`provider_of` in `code/model.py`). Nothing here is redrawn, recoloured, traced or simplified. A
controller without a file here (GKE Gateway, AWS Gateway, unknown controllers) gets a neutral box icon.
All files were fetched on 2026-12-08.

| File | Used for | Source | Repository licence | Trademark owner and terms |
|------|----------|--------|--------------------|---------------------------|
| `cilium.svg` | Cilium | https://github.com/cncf/artwork/blob/99e5ecd550bc065e5af27e55e9e64652ad6f6111/projects/cilium/icon/color/cilium_icon-color.svg | CNCF artwork repository | Cilium / CNCF |
| `envoy.svg` | Envoy and Envoy Gateway (`envoyproxy`) | https://github.com/cncf/artwork/blob/99e5ecd550bc065e5af27e55e9e64652ad6f6111/projects/envoy/icon/color/envoy-icon-color.svg | CNCF artwork repository | Envoy / CNCF |
| `istio.svg` | Istio | https://github.com/cncf/artwork/blob/99e5ecd550bc065e5af27e55e9e64652ad6f6111/projects/istio/icon/color/istio-icon-color.svg | CNCF artwork repository | Istio / CNCF |
| `contour.svg` | Contour | https://github.com/cncf/artwork/blob/99e5ecd550bc065e5af27e55e9e64652ad6f6111/projects/contour/icon/color/contour-icon-color.svg | CNCF artwork repository | Contour / CNCF |
| `traefik.svg` | Traefik | https://github.com/traefik/traefik/blob/43b27758c5ffc5fd92f50652fa1bcb7a4d97cf2b/webui/public/icons/safari-pinned-tab.svg (the Traefik mark) | MIT (the code; the licence does not cover the mark) | Traefik Labs. No public trademark page found. |
| `nginx.svg` | NGINX and NGINX Gateway Fabric | https://github.com/nginx/nginx.org/blob/87b9765228f78ef8813bc84bb79abb476371ee6f/img/nginx_logo.svg (the official logo: mark and wordmark) | 2-clause BSD-style `LICENSE` of the website repository (Igor Sysoev, Nginx, Inc.) | F5, Inc. https://www.f5.com/company/policies/trademarks |
| `kong.svg` | Kong, shown on light tiles | Kong brand kit https://konghq.com/brand, file `Logos For Light Backgrounds/SVG/Kong-Logomark-transparent.svg` in https://assets.prd.mktg.konghq.com/files/2026/04/69d575c7-kong-press-kit.zip (SHA-256 `f367990c60513b13638fd50e887c5e30c32417d70959033d09b5e57a6045ffde`) | Not a repository: published by Kong for press and partner use | Kong Inc. https://konghq.com/brand (brand guidelines inside the kit) |
| `kong-dark.svg` | Kong, shown on dark tiles | Same kit, file `Logos For Dark Backgrounds/SVG/Kong-Logomark.svg` (SHA-256 `fdea6f71b15e0d2c2e8ba25e11bce7374123d80544ef00e32a7061f67554da0a`) | as above | as above |
| `haproxy.svg` | HAProxy | https://cdn.haproxy.com/assets/our_logos/haproxy-icon.svg (the icon HAProxy publishes as the favicon of https://www.haproxy.com/; SHA-256 `5b09f3fc5a0c12d4a2ff6db9fbaa9753e408db10b882d06a624a491bcb718241`) | Not a repository: no SVG logo exists in the project's GitHub repositories | HAProxy Technologies. https://www.haproxy.com/legal/haproxy-trademark-policy |

The Envoy Gateway project publishes `site/assets/icons/logo.svg`
(https://github.com/envoyproxy/gateway/blob/4b0f61cdba7ea775b3a854a06a35e5e227cf92aa/site/assets/icons/logo.svg);
it is byte-for-byte the same artwork as the CNCF Envoy icon, so one file serves both keys.

## Presentation

Each logo sits on one quiet tile. Cilium and HAProxy, whose marks have dark parts, use a white tile in
both themes. Kong ships a separate mark for dark backgrounds, which is used in the dark theme. The NGINX
file contains the mark and the wordmark; the tile shows only the mark by positioning the image (the
file itself is not cropped or edited).

## Trademarks

All logos are trademarks of their respective owners. They appear only to identify which controller a
cluster runs and imply no endorsement or affiliation. This repository's license does not grant any right
to them. The owners' terms differ: Kong asks that its logo is not edited or recoloured and that
partners check with it before wider use; HAProxy Technologies asks for a trademark attribution next to its
mark (this project states it here and in THIRD_PARTY_NOTICES.md). If you are a rights holder and want a
logo removed or changed, please open an issue and it will be handled promptly.

# Provider logos

Official, **unmodified** SVG files, shown next to the gateway controller the dashboard detects
(`provider_of` in `code/model.py`). Nothing here is redrawn, recoloured or simplified. A controller
without a file here gets a neutral box icon instead.

| File | Used for | Source (pinned) | Fetched |
|------|----------|-----------------|---------|
| `cilium.svg` | Cilium | https://github.com/cncf/artwork/blob/99e5ecd550bc065e5af27e55e9e64652ad6f6111/projects/cilium/icon/color/cilium_icon-color.svg | 2026-12-08 |
| `envoy.svg` | Envoy and Envoy Gateway (`envoyproxy`) | https://github.com/cncf/artwork/blob/99e5ecd550bc065e5af27e55e9e64652ad6f6111/projects/envoy/icon/color/envoy-icon-color.svg | 2026-12-08 |
| `istio.svg` | Istio | https://github.com/cncf/artwork/blob/99e5ecd550bc065e5af27e55e9e64652ad6f6111/projects/istio/icon/color/istio-icon-color.svg | 2026-12-08 |
| `contour.svg` | Contour | https://github.com/cncf/artwork/blob/99e5ecd550bc065e5af27e55e9e64652ad6f6111/projects/contour/icon/color/contour-icon-color.svg | 2026-12-08 |

The Envoy Gateway project publishes `site/assets/icons/logo.svg`
(https://github.com/envoyproxy/gateway/blob/4b0f61cdba7ea775b3a854a06a35e5e227cf92aa/site/assets/icons/logo.svg);
it is byte-for-byte the same artwork as the CNCF Envoy icon, so one file serves both keys.

No logo is shipped for NGINX, Traefik, Kong, HAProxy, GKE Gateway and AWS Gateway: their owners'
brand terms do not clearly allow redistributing the marks with this project, so those controllers show the
neutral box icon.

## Trademarks

All logos are trademarks of their respective owners (Cilium, Envoy, Istio and Contour are projects of
the Cloud Native Computing Foundation). They appear only to identify which controller a cluster runs and
imply no endorsement or affiliation. This repository's license does not grant any right to them.
If you are a rights holder and want a logo removed, please open an issue.

# Third-party notices

Gateway API UI itself is licensed under the [Apache License 2.0](LICENSE); copyright 2026 The Liftway Authors, see
[NOTICE](NOTICE). The files below are
bundled with it under their own terms. Python dependencies are installed from PyPI at build time
and are not redistributed in this repository; their licenses are available from the respective
packages (`code/requirements.txt` lists the exact versions).

## Alpine.js

- Files: `code/static/vendor/alpine.min.js`
- Project: https://alpinejs.dev/ (https://github.com/alpinejs/alpine)
- License: MIT

```
MIT License

Copyright (c) Caleb Porzio and contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Lucide

- Files: `code/static/icons/*.svg` (individual, unmodified icon files; list and versions in
  `code/static/icons/README.md`, source: the `lucide-static` package 1.80.0, plus icons shared with the
  Liftway product)
- Project: https://lucide.dev/ (https://github.com/lucide-icons/lucide)
- License: ISC. Parts derived from Feather are MIT-licensed (Copyright (c) 2013-2022 Cole Bemis). The
  license text is in `code/static/icons/LICENSE`.

## Provider logos

- Files: `code/static/vendor/logos/*.svg` (Cilium, Envoy / Envoy Gateway, Istio, Contour, Traefik,
  NGINX, Kong, HAProxy)
- Official, unmodified artwork. Cilium, Envoy, Istio and Contour come from the CNCF artwork repository
  (https://github.com/cncf/artwork, pinned commit `99e5ecd550bc065e5af27e55e9e64652ad6f6111`); Traefik from the `traefik/traefik`
  repository (commit `43b27758c5ffc5fd92f50652fa1bcb7a4d97cf2b`); NGINX from the `nginx/nginx.org` repository (commit `87b9765228f78ef8813bc84bb79abb476371ee6f`);
  Kong from the vendor's brand kit (https://konghq.com/brand); HAProxy from the icon HAProxy publishes at
  `cdn.haproxy.com`. Exact URLs, hashes, repository licences and trademark pages are listed per file in
  [code/static/vendor/logos/README.md](code/static/vendor/logos/README.md).
- These marks are **trademarks of their respective owners**: Cilium, Envoy, Istio and Contour (Cloud Native
  Computing Foundation projects), Traefik (Traefik Labs), NGINX (F5, Inc.), Kong (Kong Inc.) and HAProxy
  (HAProxy Technologies). They are shown only to identify which gateway controller a cluster runs and do
  not imply any endorsement or affiliation. The license of this repository does not grant any right to
  these marks, and a repository's open source licence does not license its trademarks.
- HAProxy trademark attribution: HAProxy is a trademark of HAProxy Technologies. Kong is a trademark of
  Kong Inc. NGINX is a trademark of F5, Inc. Traefik is a trademark of Traefik Labs.
- A rights holder who wants a logo removed or changed can ask by opening an issue.

## Geist fonts

- Files: the Geist and Geist Mono font files shipped with the user interface (added together with the
  redesigned UI)
- Project: https://vercel.com/font (https://github.com/vercel/geist-font)
- Copyright 2024 The Geist Project Authors
- License: SIL Open Font License, Version 1.1 (https://openfontlicense.org). The full license text
  must accompany the font files in the repository (`OFL.txt` next to them).

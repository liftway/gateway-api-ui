# Third-party notices

Gateway API UI itself is licensed under the [Apache License 2.0](LICENSE). The files below are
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

- Files: `code/static/vendor/lucide.min.js` (version 0.395.0)
- Project: https://lucide.dev/ (https://github.com/lucide-icons/lucide)
- License: ISC. Parts derived from Feather are MIT-licensed (Copyright (c) 2013-2022 Cole Bemis).

```
ISC License

Copyright (c) for portions of Lucide are held by Cole Bemis 2013-2022 as part of Feather (MIT).
All other copyright (c) for Lucide are held by Lucide Contributors 2022.

Permission to use, copy, modify, and/or distribute this software for any purpose with or without
fee is hereby granted, provided that the above copyright notice and this permission notice appear
in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH REGARD TO THIS
SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE
AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT,
NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF
THIS SOFTWARE.
```

## Provider logos

- Files: `code/static/vendor/logos/*.svg` (Cilium, Envoy, Istio, NGINX)
- These marks are **trademarks of their respective owners** (Cilium and Envoy are Cloud Native
  Computing Foundation / Linux Foundation projects; Istio is a CNCF project; NGINX is a trademark of
  F5, Inc.). They are shown only to identify which gateway controller a cluster runs and do not imply
  any endorsement or affiliation. Each file is used under the owning project's brand and logo
  guidelines; the license of this repository does not grant any right to these marks. See
  [code/static/vendor/logos/README.md](code/static/vendor/logos/README.md). If you are a rights holder
  and want a logo removed or changed, please open an issue.

## Geist fonts

- Files: the Geist and Geist Mono font files shipped with the user interface (added together with the
  redesigned UI)
- Project: https://vercel.com/font (https://github.com/vercel/geist-font)
- Copyright 2024 The Geist Project Authors
- License: SIL Open Font License, Version 1.1 (https://openfontlicense.org). The full license text
  must accompany the font files in the repository (`OFL.txt` next to them).

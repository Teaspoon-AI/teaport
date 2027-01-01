---
title: Open-source licenses
description: Which licenses cover teaport, where their texts are on a device, and where the source of the LGPL libraries is.
---

teaport is licensed under the MIT license. The brain package also contains third-party Python packages, each under its own license, and the engine has license terms of its own. This page says where each license text is.

<!-- source: LICENSE:1-3#34fc7ea6; THIRD_PARTY_LICENSES.md:3-6#b9e3b72d -->

## teaport's license

The teaport repository, including the brain and the plugin, is under the MIT license, copyright 2026 Teaspoon AI. The `LICENSE` file at the root of the repository has the text, and the brain package installs it in its `copyright` file.

<!-- source: LICENSE:1-3#34fc7ea6; THIRD_PARTY_LICENSES.md:3-3#4f6dcb4d; packaging/nfpm.yaml:22#7924db66; packaging/deb/copyright:6-10#a558a392 -->

## License files on the device

The brain package installs these files. The table lists where each one is and what it holds.

| Location | What it holds |
| --- | --- |
| `/usr/share/doc/teaport-brain/copyright` | The text of teaport's MIT license, and a note that the Python packages in the brain keep their own licenses. |
| `/usr/share/doc/teaport-brain/THIRD_PARTY_LICENSES.md` | The brain's third-party components, their licenses, and the notes on the three LGPL libraries. |
| `teaport_brain/static/OFL-dm-sans.txt` and `OFL-archivo.txt`, in the brain package under `/opt/teaport/brain/lib/python3.12/site-packages/` | The SIL Open Font License 1.1 and copyright lines of the two fonts, DM Sans and Archivo, that the configuration and licenses pages use. The package carries the font files themselves beside them, so the pages load nothing from Google. |
| The `.dist-info` directory of each Python package, under `/opt/teaport/brain/lib/python3.12/site-packages/` | That package's own license files. |
| `THIRD_PARTY_NOTICES.txt` in the install root, `/opt/teaport` by default | The attributions for the components the engine is built from. The installer downloads it with the engine. |

<!-- source: packaging/nfpm.yaml:71-76,226-240#f61e6e53; packaging/deb/copyright:6-36#cbeddc17; THIRD_PARTY_LICENSES.md:81-86#6d99e3e2; install.sh:162,1179,1584#12015c61; packaging/nfpm.yaml:71-76,226-241#873f7aec -->

## See the licenses on the device

The configuration page has an Open-source licenses link at the bottom. It opens a page with the notices the package installs, including the two font licenses, and the Python packages in the brain with each one's version and license. Select a package to read its license text. The page is `/settings/licenses` on the Settings site and `http://127.0.0.1:7861/licenses` on the device itself. Like the configuration page, it loads its data with the Settings session or the token.

<!-- source: brain/teaport_brain/static/config.html:404#8731c6bc; brain/teaport_brain/config_ui.py:491-502#526a7abf; brain/teaport_brain/gateway_server.py:880#db147ffa; brain/teaport_brain/config_ui.py:109-126#bd8be0ba; brain/teaport_brain/licenses.py:26-32#71f1da32 -->

`teaport licenses` shows the same on the command line. See the [teaport licenses](/reference/cli/#teaport-licenses) reference.

## The engine's license

The engine is a separate component with its own license terms. The installer shows the engine license and asks you to accept it by typing `accept`. It then asks who accepts it: your email address, and whether the engine is for your personal use or under a Teaspoon AI license, whose ID it asks for.

The installer records your acceptance with Teaspoon AI, together with the license version, the exact text you accepted, the installer's version, your device's IP address and a hash of its machine ID. The engine and its models download only after that. The installer also keeps a record in `eula-accepted.json` in the state directory, `/var/lib/teaport` by default, readable only by root. It asks again when the license version changes, when that record is missing, and when Teaspoon AI no longer has the acceptance on record, for example 7 years after it was made.

To accept without the prompt, name the version you read: `--accept-eula=<version>`, with the version the license names, and give `--email`, plus `--license-id` for licensed use. A bare `--accept-eula`, or another version, stops the installer.

<!-- source: THIRD_PARTY_LICENSES.md:3-5#1e314cfb; install.sh:164,195-206,590-622,736-855#c5fcfb62; worker/src/index.js:336-342,466-471#6632aab6; install.sh:663-674#bffd8d4a -->

On a device that ships ready to set up, such as a Teaspoon AI device, Teaspoon AI installs the engine before the device ships, and you accept the engine license during setup instead, on the setup page or in the settings (see [Accept the license](/guides/wifi-setup/#accept-the-license)). The device records your acceptance with Teaspoon AI: your email address, whether the device is for personal use or for a business, the license version and the exact text you accepted, and a hash of the device's serial number, the same one Teaspoon AI recorded when it installed the device. On a release that comes with the commercial license terms, setup shows them with the engine license and you accept both together: the record then also holds the terms' version and exact text, and for a business, the company's name and the name and role of the person who accepted for it. The acceptance itself names no license key: the device links it to its license key afterwards, with a secret that only the device holds, and that link is what records you as the device's owner. The device keeps the same record in `eula-accepted.json`, so a later installer run or `teaport update` doesn't ask again. Until you accept, only setup waits; the engine works under the device's license key.

<!-- source: brain/teaport_brain/license_accept.py:31-36,61-73#1fb65c32; brain/teaport_brain/license_link.py:1-15#f5c3a39b; install.sh:71-78#0a20eb5f -->

After the engine download, the installer also asks Teaspoon AI for the engine license key, a file signed for your device that the engine checks: for personal use a key that lasts a year, which the device renews, and on a device that ships ready to set up, the key that comes with its Commercial License. The request carries IDs only. [The engine license key](/reference/installer/#the-engine-license-key) describes it.

<!-- source: brain/teaport_brain/license_key.py:11-18#333ddc7f -->

## The LGPL libraries

Three libraries in the brain package are under the GNU Lesser General Public License (LGPL): soxr, which resamples audio, and libsndfile, which reads and writes audio files, both 2.1 or later, and num2words, which converts numbers to words, version 2.1. The package contains all three unmodified. soxr links libsoxr into its Python extension, libsndfile is a shared object in the soundfile package, and num2words is plain Python.

<!-- source: THIRD_PARTY_LICENSES.md:58-80,99-101#7d35d2ad -->

You can replace any of them. The source of the exact versions in the brain package is in the source distributions on PyPI and in the upstream projects: [soxr](https://github.com/dofuuz/python-soxr), [libsndfile](https://github.com/libsndfile/libsndfile), [soundfile](https://github.com/bastibe/python-soundfile), and [num2words](https://github.com/savoirfairelinux/num2words). Replacing a file in `/opt/teaport/brain` shows up in `teaport doctor` as a changed file, and the next install of the package restores the shipped one. The [third-party licenses file](https://github.com/Teaspoon-AI/teaport/blob/main/THIRD_PARTY_LICENSES.md) in the repository describes how to replace each library and how to keep a replacement.

<!-- source: THIRD_PARTY_LICENSES.md:87-106#5f3ab273 -->

## What's next

- [Installer reference](/reference/installer/)
- [Update teaport](/guides/updating/)

# Public Windows and Android releases

One GitHub release contains the Windows setup, Android APK and both update
feeds. Anyone can download them from the [public releases page](https://github.com/littleeeeebit/wiki-agent/releases).
The release tag and `release.json` identify the exact source revision.

## Signing ownership

The repository owner controls the GitHub release permissions and authorizes
the first public release. Use an owner account with MFA. Give release access
only to maintainers who need it. Use a separate build checkout and keep the
following credentials in owner-controlled storage outside tracked files.

| Identity | Storage and access | Recovery |
| --- | --- | --- |
| Windows Authenticode publisher (optional) | Owner's existing publicly trusted signing identity, held by a hardware token or the approved provider's HSM. Keep provider credentials and MFA recovery with the owner. | Restore authorized access through the provider. Renew under the same publisher identity and verify app and setup on clean Windows. |
| Tauri desktop updater | Owner's dedicated encrypted update private key and password. Set `TAURI_SIGNING_PRIVATE_KEY` to the private-key file in the signing session and supply its `.pub` file separately. | Restore the private key and password from encrypted backups. Installed versions pin that public key. If the key is lost, use an installer with the replacement key. Verify its digest through a trusted owner announcement before running it. |
| Android APK | Existing `dev.wikiagent.mobile` key. Keep `raw/android-signing/release.p12` and `password.dpapi` restricted to the owner's Windows account. Pin `android/release-signing.sha256`. | DPAPI recovery on the original machine uses the same account. Keep an encrypted off-machine backup of the keystore and its recoverable password. Import it through `WIKI_ANDROID_KEYSTORE` and `WIKI_ANDROID_KEY_PASSWORD` on the replacement signer. Losing this identity blocks ordinary in-place Android updates. |

Use the owner's existing Windows publisher identity when available. A release
can ship without Authenticode within the owner's zero budget. A new
certificate, purchase or subscription requires explicit budget approval and
account setup. Use SHA-256 and a trusted RFC 3161 timestamp for Authenticode. Never attach
signing configuration, credentials, private keys, local paths, logs or stage
directories to a release. The asset list below is complete.

## Prepare the release

1. Choose a version above the last installed and published versions and add its
   user-facing notes to `docs/windows-releases.json`. Use numeric versions.
   Android uses `major * 1000000 + minor * 1000 + patch`, above the migrated APK's
   code 6. Reserve `0.1.16` and `0.1.17` for rehearsal. `0.1.18` is the proposed
   first public version.
2. Check out the exact candidate SHA in a dedicated clean release checkout
   at a short Windows path. NSIS must be able to open the longest bundled
   Python dependency path within the legacy Windows path limit.
   Prepare the [Windows tools](windows-release.md) and [Android tools](mobile.md).
   Install `requirements-dev.txt` and run `npm --prefix web ci`. Configure the
   SDK, JDK and signing credentials in the release process environment. Keep
   the checkout on that commit until both builds finish.
3. If using Authenticode, put the Windows signing settings in a private JSON file. For a Windows
   certificate-store signer, supply `certificateThumbprint`, `digestAlgorithm`
   (`sha256`), the HTTPS `timestampUrl` and `tsp` (`true`). For a provider
   adapter, use `{"signCommand":{"cmd":"C:/signing/sign.exe","args":["%1"]}}`
   with the actual absolute executable and its arguments. `%1` is Tauri's
   placeholder for each binary. Keep any secret arguments in the provider's
   credential store. Pass the expected certificate display name as `--publisher`.
4. Run `tool/build_public_release.py` with Python and the `prepare` subcommand.
   Keep the Tauri update key and existing Android signing identity available.
   For the first release, pass `$releaseSha` as `--revision`, `0.1.18` as
   `--version` and `$updatePublicKey` as `--updater-public-key`.

   Add `--windows-signing $signingConfig --publisher $publisher` together when
   using Authenticode. The builder then verifies the embedded, timestamped
   publisher signatures on both the application and NSIS setup. In either mode
   Tauri signs the setup with the updater key and binds its version. The Android build verifies the package identity, version,
   v2/v3 signatures, pinned certificate, permissions and alignment. A failed
   build leaves its files for diagnosis without producing an `assets` folder.
5. Inspect `raw/public-releases/<version>/assets`. It contains only
   `wiki-agent_<version>_x64-setup.exe`, its `.sig`, `latest.json`,
   `wiki-agent-<version>.apk`, `android-update.json` and `release.json`.
   The receipt carries the source SHA, version, publisher, Android certificate,
   and SHA-256 for every other asset. `windowsPublisher` is `null` for a build
   without Authenticode. Keep the receipt and the digest of the
   receipt itself with the approval record. Use `release-notes.md` beside
   `assets/` for the release body. It explains possible Windows warnings or
   blocks when the installer lacks Authenticode. Keep the full Windows payload and Android
   build output local.

## Accept and publish

For `v0.1.18`, the owner waived fresh-install acceptance on both platforms
and the live Windows installer and automatic restart test. Use the signed
Windows rehearsal packages to check download, cancellation, retry and data
preservation across a manual restart. The paired phone still exercises the
Android in-app upgrade and reconnection. Record the waived checks and the
observed results before publishing.

1. Build `0.1.16` and `0.1.17` from the same revision with `prepare`, supplying
   both `--windows-test-feed` (ending in `/latest.json`) and
   `--android-test-feed` (ending in `/android-update.json`). Use isolated HTTPS
   hosting authorized by the owner. Place each update asset beside its feed on
   the test host. The test builds carry these feed URLs. Use the same Android
   release key, Tauri updater key and Authenticode mode across both versions.
   The existing Workers test host can use the compressed-asset procedure in
   [Hosting the update test feed](windows-update-test-feed.md#combined-rehearsal-on-workers).
2. On clean Windows, install the older package and run the [Windows checklist](windows-release.md).
   Create sample settings and task records, and open working and idle windows.
   Pair a physical Android phone at a fixed HTTPS hostname. Run the
   [Android checklist](mobile.md) without uninstalling the older APK. Capture
   both successful fresh installation and an upgrade on separate test profiles.
3. Offer the newer version. Interrupt the downloads on both devices. Also
   try HTTP errors, malformed metadata, a wrong Windows update signature and a
   mismatched Android APK digest. Keep the old processes and data usable.
   Restore the correct feed. Test declining desktop installation with work in
   another window, then confirm after saving work. Confirm Android's install
   screen after verification and cancel once before a successful retry.
4. Reopen both apps. Check installed version, PC settings and task records,
   approval history and the phone's existing saved origin and orientation.
   Re-enable the fixed PC connection if needed and verify reconnection without
   new pairing. Record results, device/OS, source SHA and artifact hashes under
   `raw/desktop/acceptance/` and `raw/android/`. On the clean Windows environment,
   install the final production setup and record the publisher status. If the receipt
   names a publisher, verify both embedded signatures against it. Otherwise,
   record whether Windows warns or blocks and leave its security settings enabled.
   Verify the production APK on the physical device and record its digest.
5. Present the concrete production candidate to the owner with the source
   SHA, version, notes, publisher, asset names and digests, acceptance results
   and public destination. Wait for explicit approval of that candidate before
   transferring or publishing it. A draft or earlier approval does not
   authorize different bytes or a different source SHA.
6. Create the release for the approved `v<version>` tag at the approved commit.
   Upload only the six prepared assets and use the approved notes. Check the
   intended tag and asset digests in the draft, then publish it as the latest
   stable release. Never replace the assets of a published version. If a
   published update needs repair, ship a higher version with the same Tauri and Android keys.
7. Verify the actual destination without maintainer authentication. Run
   `tool/build_public_release.py` with Python and the `verify-public` subcommand.
   Pass `0.1.18` as `--version` and `$approvedReceiptSha256` as `--receipt-sha256`.

   The verifier checks the approved local receipt, reads the public tag and downloads the versioned assets and
   both `latest/download` manifests anonymously. It compares the exact sizes
   and SHA-256 values with the local candidate. Also open the public release
   page in a signed-out browser and check discovery from the installed apps.

## PC and phone compatibility

Both APK generations load the paired PC's interface through the existing HTTPS
companion protocol. Desktop and Android update independently. Use the same
stable PC hostname when testing these combinations.

| PC | Phone | Expected behavior |
| --- | --- | --- |
| Legacy PC with mobile pairing | Existing pre-Tauri Android APK | Pairing, work and approval continue. Update the PC first, then install the public APK over the existing app. |
| Legacy PC with mobile pairing | Tauri Android APK | Android release discovery works independently. Legacy PC screens can expose desktop-only controls in the Tauri WebView. Upgrade the PC or use the browser companion until the PC is upgraded. |
| New PC release | Existing signed Android APK | The pairing protocol and saved origin continue. APKs without update discovery use the public download for their first upgrade. |
| New PC release | New Android APK | Both apps discover releases and update independently. The PC continues owning tasks, settings and execution. |

A disconnected phone can check Android releases. Access to PC work still
requires the PC's HTTPS connection. A temporary tunnel changes hostname on
restart and requires a new pairing link. For interrupted installs and user
instructions, see [Windows setup](chat-setup.md) and [mobile setup](mobile.md).

Earlier Windows rehearsal builds keep their isolated feed. To move one to the
production feed, run the approved production setup over the existing program
and reopen it with the same user-data directory.

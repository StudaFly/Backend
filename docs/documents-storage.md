# Documents storage

The "Espace Documents" stores the students' personal files: passport, visa, insurance, learning
agreement… It covers US-21 (secure storage), US-22 (offline on mobile), US-23 (expiry reminders),
US-24 (categories) and US-25 (scan, link to a checklist task).

**Who can read a document:** its owner, and nobody else. School staff (B2B) and platform admins
have no access, neither to the content nor to the metadata (name, category, expiry). A school that
needs proof uses a checklist task ("Scanner ton passeport"): it sees the task done, never the file.
Any request on someone else's document answers `404`, as if it did not exist.

Out of scope: end-to-end encryption, OCR, offline access on the web, an offline upload queue,
sharing with parents.

---

## 1. Local setup

```bash
make services          # PostgreSQL, Redis and RustFS (S3-compatible) from docker/docker-compose.yml
make documents-key     # prints a new master key (base64, 32 bytes)
make db-setup          # migrations + seeds + `make storage-bucket` (creates the private bucket)
make run
```

`.env` (see `.env.example`):

| Variable | Development | Production |
|---|---|---|
| `STORAGE_ENDPOINT_URL` | `http://localhost:9000` | `https://<ACCOUNT_ID>.eu.r2.cloudflarestorage.com` |
| `STORAGE_BUCKET` | `studafly-documents` | the R2 bucket |
| `STORAGE_ACCESS_KEY_ID` / `STORAGE_SECRET_ACCESS_KEY` | `studafly` / `studafly-dev-secret` | R2 API token (secret manager) |
| `STORAGE_REGION` | `auto` | `auto` |
| `DOCUMENTS_MASTER_KEY` | output of `make documents-key` | its own key (secret manager) |
| `DOCUMENTS_MAX_FILE_SIZE_MB` | 15 | 15 |
| `DOCUMENTS_USER_QUOTA_MB` | 250 | 250 |
| `DOCUMENTS_UPLOADS_PER_HOUR` | 30 | 30 |
| `DOCUMENTS_EXPIRING_SOON_DAYS` | 30 | 30 |
| `DOCUMENTS_REMINDER_DAYS` | `[90,30,7]` | `[90,30,7]` |
| `DOCUMENTS_EXPORTS_PER_HOUR` | 5 | 5 |
| `DOCUMENTS_ACCESS_LOG_RETENTION_DAYS` | 365 | 365 |

- RustFS console: <http://localhost:9001>, with the storage credentials above.
- Without `DOCUMENTS_MASTER_KEY`, the documents routes answer `503 DOCUMENTS_KEY_MISSING`; the
  rest of the API works.
- Without `STORAGE_ENDPOINT_URL`, an in-memory backend is used (tests only: files are lost at
  restart).
- Each environment (dev, staging, production) has **its own** master key and bucket. Never copy a
  production key to a laptop.

---

## 2. Production: Cloudflare R2 runbook

The data must stay in the EU (GDPR). R2 offers an EU jurisdiction: the objects are stored and
processed in the EU only. **The jurisdiction is chosen when the bucket is created and can never be
changed.**

1. Cloudflare dashboard → R2 → *Create bucket*:
   - name: `studafly-documents-prod`;
   - location: **Specify jurisdiction → European Union (EU)**;
   - storage class: Standard.
2. Leave the bucket **private**: no public `r2.dev` URL, no custom domain, no CORS rule. The API
   is the only client; browsers and phones never reach the bucket.
3. R2 → *Manage API tokens* → *Create API token*:
   - permission: **Object Read & Write**;
   - scope: **this bucket only**;
   - optional: restrict to the API servers' IP addresses.
   Keep the *Access Key ID* and *Secret Access Key* in the secret manager.
4. Configure the API:
   ```
   STORAGE_ENDPOINT_URL=https://<ACCOUNT_ID>.eu.r2.cloudflarestorage.com
   STORAGE_REGION=auto
   STORAGE_BUCKET=studafly-documents-prod
   ```
   The `.eu.` part is required: an EU bucket is only reachable through the EU endpoint.
5. `make storage-bucket` refuses to run in production on purpose: the bucket is created by hand,
   as above.
6. Check: upload a document from the app, then make sure the bucket holds an object
   `documents/<user id>/<document id>` whose content is not readable.

Before going live, confirm in the current Cloudflare documentation (R2 → *Data location*) that the
EU jurisdiction is still offered on the account's plan, and record the decision in the processing
register.

Cloudflare also encrypts the objects at rest. That is in addition to our encryption, never a
replacement for it: Cloudflare can read what it encrypts, it cannot read what we encrypt.

---

## 3. Encryption

Implemented in `src/app/core/document_crypto.py` with the `cryptography` library (AES-256-GCM).
No home-made cryptography.

```
DOCUMENTS_MASTER_KEY (KEK, env only)
   └── wraps → user data key (DEK, one per user, table user_document_keys, key_version)
                  └── encrypts → each file (random 96-bit nonce, stored in documents.nonce)
```

- **Files.** AES-256-GCM under the owner's DEK. The associated data
  `studafly:doc:v1:<owner_id>:<document_id>` binds a ciphertext to its row: an object copied to
  another document or user fails to decrypt (`DOCUMENT_INTEGRITY_ERROR`), nothing is returned.
- **Data keys.** Wrapped by the master key with the associated data `studafly:dek:v1:<user_id>`.
  The master key never touches a file.
- **Storage keys.** `documents/<owner_id>/<document_id>`: opaque UUIDs. The file name, the category
  and the expiry date only exist in PostgreSQL.
- **Before encryption** (`document_files.py`): the type is read from the content (magic bytes),
  never from the extension; only PDF, JPEG and PNG are accepted. Images are re-encoded without
  their metadata (EXIF GPS position, device, date; XMP). Pictures above 50 Mpx are refused. The
  SHA-256 of the clean content is stored, so the mobile app can check its offline copies.
- **Reading.** `GET /documents/{id}/content` decrypts in memory and answers with
  `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.
- **Logs.** No file name, no content, no personal data: only ids and an error code.

### Crypto-shredding

Deleting a user's DEK makes every copy of their files unreadable, including copies we cannot reach
(storage replicas, backups). The account purge deletes the objects, then the user row; the DEK goes
with it by cascade.

### Master key rotation

Rotation only re-wraps the data keys (a few hundred bytes per user). The files are never
re-encrypted.

1. Generate the new key: `make documents-key`.
2. In `document_crypto.py`, add the version: `KEY_VERSION = 2`, and make `_master_key(version)`
   read `DOCUMENTS_MASTER_KEY` for version 2 and `DOCUMENTS_MASTER_KEY_V1` (the old key) for
   version 1.
3. Deploy with both keys set. New data keys are wrapped with version 2; old ones still unwrap.
4. Run a one-off script: for each `user_document_keys` row with `key_version = 1`, unwrap with
   version 1, wrap with version 2, update `wrapped_key` and `key_version` (one transaction per
   batch).
5. Once no row has `key_version = 1`, remove `DOCUMENTS_MASTER_KEY_V1` and destroy the old key.

Rotate when the key may have leaked, when someone who had access to it leaves, and in any case once
a year.

> **Warning: losing the master key loses every document, for every user.** There is no recovery
> and no back door. Keep it in the secret manager, with a second copy stored offline (sealed, two
> people). Never change `DOCUMENTS_MASTER_KEY` on a running environment without the rotation
> above: every document would become unreadable at once.

---

## 4. Expiry reminders (US-23)

`document_reminder_service.py`, run by the daily `make maintenance` (or `make document-reminders`).

- Thresholds: J-90, J-30 and J-7 (`DOCUMENTS_REMINDER_DAYS`), then "expired".
- Each threshold is notified once per document (`document_reminders` table). The history is reset
  when the expiry date changes.
- When the job catches up (a document added 20 days before its expiry, missed runs), only the most
  urgent threshold is sent; the earlier ones are recorded silently.
- A document that expired more than 30 days ago gets no "expired" notification (an old passport
  kept for the record).
- **The push never contains the document name**, only its category ("Identité expire dans
  30 jours"): it goes through Apple and Google servers and shows on the lock screen. The in-app
  notification opens the document.

---

## 5. GDPR

| Topic | Measure |
|---|---|
| Purpose | Help the student keep their mobility documents and their expiry dates. |
| Legal basis | Performance of the service requested by the student (art. 6.1.b). |
| Access | Owner only (`404` otherwise). No B2B access, no admin access, not even to the metadata. |
| Minimisation | Image metadata stripped; storage keys are UUIDs; push without names; logs without personal data. |
| Location | EU: PostgreSQL and the R2 bucket (EU jurisdiction). |
| Security | Envelope encryption (section 3), private bucket, TLS, quotas and rate limits. |
| Traceability | `document_access_logs`: who, which document id, which action (upload, view, download, update, delete, export), when. No name, no content. Never exposed by the API. Kept 365 days (`DOCUMENTS_ACCESS_LOG_RETENTION_DAYS`), purged by the daily maintenance and with the account. |
| Right of access and portability | `GET /users/me/export/archive`: a ZIP with `donnees.json` (all the account data), `LISEZMOI.txt` and the decrypted documents sorted by mobility and category. Limited to 5 per hour. Available on the web profile page. |
| Erasure | Deleting a document deletes its object at once. Deleting a mobility deletes its documents. Deleting the account (`DELETE /users/me`) schedules the purge after 30 days (`ACCOUNT_DELETION_DELAY_DAYS`); the purge deletes the objects, the access logs, and the data key (crypto-shredding). |
| Devices | Mobile offline copies are encrypted and wiped at logout (section 6). Web previews stay in memory. |

### Proposed retention policy (not implemented)

The documents are kept as long as the account exists. Proposal to validate with the DPO:

- after **24 months without login**, email the student (two reminders, one month apart);
- without an answer, schedule the account deletion as above.

This needs a `last_login_at` column, a maintenance task and an email template. Until then, the
retention period stated in the privacy policy must be "until the account is deleted".

---

## 6. Mobile: offline copies and lock (US-22)

The student chooses, document by document, "Disponible hors-ligne" (on by default for the
categories with an expiry date). The copy is downloaded once, then checked against the SHA-256 the
API announced.

- **Content.** One file per document in the app's private folder,
  `offline-docs/<document id>.bin`, encrypted with AES-256-GCM (`react-native-quick-crypto`). The
  format is `version | nonce | ciphertext | tag`, with the associated data
  `studafly:offline:v1:<document id>`. The key is random, kept in the Keychain / Keystore
  (`expo-secure-store`, `WHEN_UNLOCKED_THIS_DEVICE_ONLY`): it never leaves the phone and is not in
  the backups.
- **Metadata** (names, dates) and the profile snapshot used for an offline start are in an
  encrypted MMKV (AES-256, key in the Keychain).
- **Sync.** Online, the list is compared with the copies: deleted on the web → copy removed;
  content changed → downloaded again; name changed → metadata updated.
- **Integrity.** A copy whose decryption or SHA-256 fails is deleted, never shown.
- **Previews.** Decrypted into a temporary file, deleted when the preview closes and at the next
  start after a crash.
- **End of session.** Logout, account deletion or a `401` wipes the files, the metadata and the
  key, even offline.
- **Lock.** Face ID / Touch ID / fingerprint, with the phone's code as fallback, before anything is
  shown. On by default; turning it off asks for authentication. It locks again after 60 seconds in
  the background.
- **Android.** `allowBackup: false`. On iOS the backups only hold ciphertext, whose key is not
  backed up.

---

## 7. Web

- Previews are built from the decrypted content in memory (`blob:` URL), released when the preview
  closes. Nothing is written to the browser storage; no offline access on the web.
- If a Content-Security-Policy is added to the web app, it must allow `blob:` in `img-src` and
  `frame-src`, or previews break.
- The API exposes `Content-Disposition` through CORS (`expose_headers` in `main.py`), so the web app
  can name the downloaded archive. Without it, the app falls back to
  `studafly-export-YYYY-MM-DD.zip`.

---

## 8. API summary

```
GET    /mobilities/{id}/documents    ?category=&q=&checklistTaskId=&page=&perPage=
POST   /mobilities/{id}/documents    multipart: file, category, displayName?, expiresAt?, checklistTaskId?
GET    /documents/usage              used bytes / quota
GET    /documents/{docId}
GET    /documents/{docId}/content    ?download=true
PATCH  /documents/{docId}            displayName, category, expiresAt, checklistTaskId, mobilityId
DELETE /documents/{docId}
GET    /users/me/export/archive      ZIP: data + decrypted documents
```

Error codes: `FILE_TOO_LARGE` (413), `UNSUPPORTED_FILE_TYPE` (415), `DOCUMENTS_QUOTA_EXCEEDED` (409),
`TOO_MANY_UPLOADS` / `TOO_MANY_EXPORTS` (429), `STORAGE_UNAVAILABLE` / `DOCUMENTS_KEY_MISSING`
(503), `DOCUMENT_INTEGRITY_ERROR` (500).

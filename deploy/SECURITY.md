# Security setup and operation

The local portals remain a fictional-data demo, bound to loopback. Production is a
separate, fail-closed mode. Do not expose the Vite or demo API servers publicly.
The code and templates do not provision TLS, Vault, an antivirus service, encrypted
disks, a remote audit host, real credentials, or a backup schedule by themselves.

## What is enforced

- Production requires individually provisioned accounts. Shared customer/persona
  login and demo account seeding are disabled. All active staff need TOTP MFA.
- Cookies are HTTP-only; production requires Secure cookies and HTTPS. Browser
  writes require a CSRF token and allowed origin. Sessions expire after 30 minutes
  idle or eight hours total. Password/role changes, disabling accounts and revocation
  invalidate existing sessions. Password changes and MFA setup are under Account security.
- Failed logins, API requests, uploads and inference calls have SQLite-persisted
  limits across local workers and restarts. These are not a distributed rate-limit
  service; use one state volume per service and gateway limits when scaling.
- Static PDF/PNG/JPEG evidence is size-limited, parsed in a bounded subprocess,
  authenticated-encrypted at rest and scanned with private ClamAV. Failed or
  unavailable scans quarantine files. Production downloads/preparation require a
  clean scan and matching original digest. Demo explicitly labels unscanned files.
  Scanner signatures and operating-system packages still need regular updates.
- Inference verifies an externally signed artifact/policy bundle before loading
  joblib. Production artifacts must be read-only to the runtime identity. Decisions
  use a pinned Vault Transit Ed25519 key; its private material never enters the app.
- Security events have an HMAC chain, append-only database triggers and a durable
  export queue to a separate TLS collector. This makes tampering detectable;
  database triggers alone cannot defend against a database administrator. Production
  writes stop if the oldest unexported event is over 60 seconds old. The admin
  Account security panel shows export backlog and recent events. Alert externally
  on rate_limit, integrity failures, repeated 401/403, collector gaps and backlog.
- Evidence and MFA seeds are application-encrypted. Customer records and financial
  SQLite data require an encrypted host volume. ENCRYPTED_STORAGE_CONFIRMED is an
  operator assertion, not disk encryption performed or verified by the application.

## Prepare a production release

1. Build both frontends with `npm ci && npm run build` in their directories. Run
   security CI and the loan workflow tests before releasing. Dependencies and
   images need regular scanning and reviewed updates; pin deployment images to
   approved digests in your release process.
2. Copy the two `*.production.env.example` files to matching `.production.env`
   files. Replace example DNS names in these and nginx.conf. Keep secrets out of
   Git. Mount each secret mode 0400/0600, readable only by runtime UID 10001; use
   separate bank/ReTrace keyrings, audit tokens and state directories. Directories
   must not allow unrelated users access. Disable unused previous-key settings.
3. Provision encrypted bank and ReTrace state volumes, owned by UID 10001, and set
   ENCRYPTED_BANK_STATE_DIR/ENCRYPTED_RETRACE_STATE_DIR for Compose. Migrate current
   data from a verified backup while both services are stopped; keep the original.
4. Provide trusted TLS certificates. Gateway needs public.crt/public.key covering
   both portal hostnames, service-ca.crt and gateway-client.crt/key. Bank needs
   bank.crt/key (SAN bank), service-ca.crt and bank-client.crt/key. ReTrace needs
   retrace.crt/key (SAN retrace) and service-ca.crt. Client certificates require
   clientAuth and servers serverAuth. Each service has its own cert subdirectory.
   Only gateway port 443 is published; keep Vault, collector and clamd private.
5. Provide a strong random service key in both services' retrace-service-key file,
   and distinct Fernet keyrings in their data-keyring files (comma-separated,
   current first). Generate Fernet keys with the `backup-key` command below.
   Never reuse the backup key as the live encryption key. Preserve keyrings in a
   separate access-controlled recovery store; losing them loses evidence/MFA access.
6. Sign reviewed artifacts **off the inference host**:

   ```sh
   python scripts/security_admin.py keygen --private /secure/offline-model.pem --public /secure/model-public-key
   python scripts/security_admin.py sign-models --private /secure/offline-model.pem --output /secure/model-bundle.json
   ```

   Mount only the public key and signed bundle to both services. Re-sign after any
   reviewed artifact or inference-policy change. Do not distribute the private key.
7. Configure a private TLS Vault Transit Ed25519 key, a narrowly scoped signing
   token, the pinned key version and its base64 raw 32-byte public key. Grant only
   signing for that key, not key export/deletion/rotation. Set VAULT_CA_FILE if
   needed. To retain old correction proof verification, import the existing issuer
   key into Vault under your operator's key-transfer procedure or retain the same
   pinned issuer; switching issuer keys is not a supported transparent migration.
   Model trust keys and decision-issuer keys are separate.
8. Deploy the independent collector below and ClamAV, then migrate evidence and
   provision/deactivate every legacy account before switching APP_ENV to production.
   Startup intentionally rejects legacy credentials, missing MFA, a missing scanner,
   unsigned/writable models, a missing managed signer or an unreachable collector.
9. Start with `docker compose -f deploy/compose.production.yml up --build -d` after
   exporting the state paths. Verify the actual TLS, mTLS, cookie flags, firewall,
   disk encryption and remote audit delivery in the target environment. These
   templates have not been deployed against your external infrastructure.

## Accounts and evidence migration

Run offline production administration from the repository with APP_ENV=production
and the complete intended DATABASE_URL, SECURITY_DB and DATA_ENCRYPTION_KEYS_FILE
configuration exported. Keep the services stopped during provisioning/migration. The security state database and
keyring are a required part of the installation. Do not accidentally use demo paths.
Passphrases are prompted, never supplied in command arguments.

```sh
python scripts/security_admin.py provision --kind staff --username officer.jane --role officer --enrollment-file /secure/jane-enrollment.json
python scripts/security_admin.py provision --kind customer --username customer.jane --customer-id MZ9002 --replace
python scripts/security_admin.py disable staff:1
python scripts/security_admin.py migrate-evidence
```

`--replace` is explicit for existing credentials. Staff provisioning always requires
an enrollment file; transfer its TOTP seed securely, have the owner enroll, then
remove the transfer file. Customers can opt into TOTP. MFA recovery is an offline
operator operation: verify identity, replace credentials/MFA, revoke sessions and
record the administrative event. There are no shared recovery codes or automatic
email recovery. Existing sessions must sign in again after enabling these controls.
Migration validates originals and preserves their recorded hashes; production
migration requires every file to pass antivirus. Review quarantined files separately.

## Separate audit collector

Deploy deploy/audit_collector.py on a different account/host and encrypted disk.
Mount AUDIT_COLLECTOR_TOKENS_FILE containing a JSON map of distinct stream names to
strong random bearer tokens, e.g. bank and retrace. Each app gets only its own token.
Protect that file mode 0600. Set AUDIT_COLLECTOR_DB to a private persistent path.
Run behind trusted TLS (or uvicorn TLS), with body/request limits and access restricted
to the services. Do not give application operators write access to collector storage.

```sh
python -m uvicorn deploy.audit_collector:app --host 0.0.0.0 --port 8443 --ssl-certfile /run/certs/audit.crt --ssl-keyfile /run/certs/audit.key
python scripts/security_admin.py verify-audit
```

Compare the verified local head to the collector's last digest for that stream.
The collector rejects changed previously anchored events and missing/reordered IDs.
Retain independent immutable backups of collector storage; a compromised collector
administrator is outside the append-only trigger boundary. Keep each stream's state
and token pairing when migrating. Do not reset IDs under an existing stream.

## Rotation and recovery

- Service keys: deploy the new key as ReTrace's active key and old key as its previous
  key, update the bank to the new key, verify traffic, then remove the previous key.
  Mounted active keys are read on requests. Restrict the overlap window.
- Encryption: prepend a new Fernet key to the mounted keyring and retain historical
  keys for existing ciphertext and audit verification. Re-encrypt/migrate under an
  offline reviewed procedure before retiring historical keys. Never remove keys just
  because a restart succeeds. Audit subject hashes change when the current key rotates.
- Vault: tokens can rotate independently. The signing key version remains pinned;
  changing the issuer/version needs an explicit historical-proof migration design.
- Model trust: deploy a newly signed reviewed bundle and pinned trust key together.
  Restart and confirm inference before resuming traffic; no unsigned fallback exists.

## Encrypted backups and restore drill

Quiesce **both** services for a coordinated backup across bank, ReTrace and their
security databases. Each SQLite snapshot is transaction-consistent including WAL;
separate snapshots are not a cross-database atomic transaction. Include all four
state databases and retain encryption keyrings and Vault recovery independently.
Schedule backups and restore drills in the deployment's protected scheduler.

```sh
python scripts/security_admin.py backup-key --output /secure/backup-key
python scripts/security_admin.py backup --database /state/bank.db --database /state/bank-security.db --database /other-state/retrace.db --database /other-state/retrace-security.db --key-file /secure/backup-key --output /backups/release.secure-backup
python scripts/security_admin.py restore --backup /backups/release.secure-backup --key-file /secure/backup-key --test
python scripts/security_admin.py restore --backup /backups/release.secure-backup --key-file /secure/backup-key --destination /recovery/empty-directory
```

Backups are authenticated-encrypted, contain digest manifests, and are integrity
checked on restore. Restore never overwrites a live/nonempty destination. Test in
an isolated environment with the matching keyrings, issuer and model release; verify
customer financial records, a signed correction and audit-chain/collector continuity
before promoting recovered state. Set an explicit retention, recovery point and
recovery time policy with the bank owner; no production schedule was activated here.

# Contributing

Thanks for helping build Sarandip in the open. Bug fixes, providers, agent adapters, protocol compatibility, tests, docs
and translations are all welcome.

## Contributor License Agreement (CLA)

External contributions need the project's **Contributor License Agreement** before a pull request is merged.
The full text is in [`docs/CLA.md`](docs/CLA.md).

- You keep the copyright to your contribution.
- You grant the maintainers a license to use and relicense it, including under commercial terms in addition
  to the open-source license. This keeps the open core and the commercial service compatible.

Until a CLA bot is configured, sign by writing in the pull request:

> I have read `docs/CLA.md` and I agree to the Contributor License Agreement.

## License

The server, tests, scripts and documentation are GNU AGPL-3.0-only (`LICENSE`). By contributing you agree that your
contribution is licensed under it, plus the CLA grant. New source files carry
`SPDX-License-Identifier: AGPL-3.0-only`.

## Ground rules

- **No secrets.** No API keys, tokens, `.env` files, real hostnames or IPs. Use `example.com` and placeholders.
  CI runs gitleaks; pull requests with secrets are closed and the secret must be rotated.
- **No personal data** in examples, tests or fixtures. Use fictional names.
- **Privacy invariants hold.** A change that breaks one of these will not be merged:
  - audio and transcripts are never written to disk or to logs;
  - ambient listening is off by default and opt-in per device, with the consent acknowledgement; it is refused for
    muted or paused devices, passes through the `Decider` hook, and is never written to disk or logs;
  - no voice identification and no emotion inference;
  - the device token is stored only as a hash; secrets are compared in constant time.
- **Protocol compatibility.** Keep `sarandip-ws-1` compatible with the firmware in
  [`sarandip-device`](https://github.com/luciocs/sarandip-device); the pairing contract is frozen. Update
  `docs/PROTOCOL-SUPPORT.md` when coverage changes.
- **Scope.** Ambient listening itself is in scope; changes must keep the invariants above and the device-side
  indicator contract (see `sarandip-device`). The per-company decision model, multi-room fleet features, admin panel, consent/audit tooling and
  company-knowledge integrations belong to the commercial hosted service and are not accepted here. The
  `Decider` hook and adapter interfaces are the extension points.
- Run `pytest`. New behaviour needs tests that use fakes and no network.
- Do not use third-party characters, logos or brand names as product identity.

## Security issues

Do not open a public issue. Use GitHub's private vulnerability reporting on this repository.

## Upstream sync

Parts of this repository are published from the maintainers' working repositories, so that the open server and the
commercial service share the same core. Pull requests are still welcome on any file: accepted changes are merged
upstream and come back in the next sync, so a merged change may reappear with small wording or formatting
differences. Please do not rewrite history in this repository; we keep it linear so syncs stay simple.

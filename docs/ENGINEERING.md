# Engineering notes

## 1. Requirements

| # | The system must | Checked by |
|---|---|---|
| R1 | Accept .docx, .txt, .md or pasted text | `test_api.py` journey and paste tests |
| R2 | Follow formatting described in plain words | `test_interpreter.py` |
| R3 | Say clearly which requests it could not follow | `test_unsupported_requests_are_reported_not_ignored` |
| R4 | Never change the author's words | `integrity.py`, run on **every** document, and its tests |
| R5 | Give correct page numbers in contents lists | `test_every_contents_entry_points_to_the_right_page` |
| R6 | Let the user correct the result in words | refine step in the journey test |
| R7 | Keep each user's documents private | `test_one_user_can_never_reach_anothers_things`, `test_ownership_holds_for_every_feature` |
| R8 | Keep what users write out of the logs | the last group of tests in `test_jobs.py` |
| R9 | Keep stored files and private texts unreadable without the master key, and refuse changed ones | `test_encryption.py` |

## 2. Structure

```
app/
  spec/        what the user wants     models.py, interpreter.py, assisted.py (optional AI)
  engine/      how it is done          readers > cleaner > structure > styler > layout > contents > integrity
               pipeline.py runs them in order; renderer.py drives LibreOffice
  jobs/        the life of any job     service.py (accept, hand over, expire), runner.py (background work),
               shared by all features  queue.py, storage.py, models.py
  documents/   the formatting feature  validation.py, service.py, router.py
  accounts/    who you are, what you may do
  core/        settings, database, middleware, rate limits, keys.py, crypto.py, columns.py (encrypted columns)
  web/static/  the interface (no build step)
  main.py      wires everything together
```

Dependencies point one way: `documents` uses `jobs` and `engine`, `engine` uses `spec`, and `spec` knows nothing else.
`jobs` does not know which features exist. `test_dependencies_point_one_way` checks this.
The engine has no idea that a web server exists, so it can be reused in a bot or a command-line tool.

A feature joins the job system by extending two classes: `JobRecord` (its table) and `JobService` (how to accept a
request, and `work()`, which does the job and returns files and column values). Queueing, ownership, quotas, expiry,
resuming after a restart and deletion are inherited. `test_jobs.py` proves it with a made-up feature.

`FormatSpec` is the contract in the middle. The interpreter only produces one; the engine only consumes one.

## 3. Decisions and trade-offs

| Decision | Why | Cost |
|---|---|---|
| Rules read the instructions; AI is optional | Free, instant, same result every time, works offline | Unusual wording is reported as not understood unless AI is switched on |
| AI never sees the document | Privacy, and it cannot rewrite anyone's work | AI cannot help with detecting headings |
| Edit the uploaded Word file instead of rebuilding it | Pictures, equations, footnotes and links survive | More difficult XML work |
| All looks go into named Word styles | The author can adjust everything later in Word | Direct formatting in the text is dropped, except bold, italic and underline |
| Measure pages with LibreOffice | Contents lists are right on opening | LibreOffice and Word can break a page differently (see 5) |
| Server-side sessions, not JWT | Sign-out and password changes take effect at once | One small database read per request |
| Threads and in-memory limits, not Redis/Celery | One process to run while the product is new | One server process only (see 6) |
| One table per feature, with shared columns from `JobRecord` | Formatting data did not have to move; each feature stays simple to query | A list of "everything I made" needs one query per feature |
| Log the kind and place of an error, never its message | Messages often quote the value that caused them | Faults are a little harder to investigate; LibreOffice's own error text is not kept |
| Each file has its own data key, sealed by the master key | Changing the master key rewrites 73 bytes of header per file, not the content | One more step to open a file |
| One master key per purpose is derived (HKDF) for files and for texts | A key never does two jobs | None worth noting |
| Encrypted columns name their column, not their row | They read and write like ordinary columns | Somebody who can write to the database could swap two names; files are bound to owner, job and file name |
| SQLite by default | Nothing to install | Move to PostgreSQL through `TIDYDOC_DATABASE_URL` (add the `psycopg` driver) when traffic grows |

## 4. Security

| Threat | Protection |
|---|---|
| Stolen database | Argon2id password hashes; session tokens stored only as SHA-256 |
| Password guessing | 6 tries per account and address in 15 minutes; same answer and timing for unknown emails |
| Cookie theft by scripts | HttpOnly, SameSite, Secure and `__Host-` in production; strict Content-Security-Policy; no inline scripts |
| Forged requests (CSRF) | Custom header plus Origin check on every change |
| Reading other people's documents | Every query filters by owner; others get 404, not 403 |
| Administrators reading documents | The admin area shows totals only |
| Zip bombs, oversized files | Limits on upload, unpacked size, entry count, XML size and picture size |
| XML entity attacks, macros, hidden calls to other servers | Refused, or neutralised before LibreOffice sees the file |
| Text crafted to slow the server | Instructions are matched clause by clause with simple patterns (timed in tests); limits on paragraph length and paragraphs per document |
| A file that hangs LibreOffice | Separate throw-away profile, time limit, whole process group killed |
| Stolen disk, backup or database | AES-256-GCM on every stored file, and on document names and reports. The key lives only in the environment |
| Changed, swapped, cut or planted files | Every 256 KB chunk is authenticated with its position, its owner, job and file name. A refusal is logged by `tidydoc.security` with ids only |
| A changed original | SHA-256 taken on arrival and compared after every run |
| Private data in the logs | Errors are logged by type and place only; database errors hide their values; unexpected errors never reach the web server's own log |
| Left-over private files | Deleted after 24 hours, on request, and with the account |

`pip-audit` reports CVE-2026-137940 in Pillow, which has no fixed release yet. It needs the `ImageMath` module, which
this app never uses: Pillow only reads picture sizes here. Upgrade when a fix is published.

Not included yet: email verification and self-service password reset (both need an email provider; until then use
`python -m app.cli reset-password`), two-factor sign-in, and a
network-isolated sandbox for LibreOffice. Sign-up reveals whether an email is already registered; this is
rate-limited.

## 5. Known limits

- Output was checked in LibreOffice and against Word's file schema, not in Microsoft Word itself.
- Page numbers match for Times New Roman, Arial, Calibri, Cambria and Courier New. For other fonts the user is
  warned to choose *Update Field* in Word.
- Heading detection is informed guesswork when a document has no numbering, styles, bold or capitals.
- Numbers the author typed in lists stay as typed text. They are not turned into automatic lists.
- References get a hanging indent. Their wording is not rewritten into APA or any other style.
- One part cannot have its own look yet ("abstract in single spacing", "captions size 10"). The request is reported
  and nothing else is changed.
- Chatbot talk ("Certainly! Here is...") and raw formulas ($x^2$) are pointed out, never removed or converted.
- Documents over 30,000 paragraphs are refused.
- Starting the server re-queues every unfinished job. With two servers, one job could run twice (to be solved together
  with the Redis queue).
- Uploads over 1 MB and LibreOffice's working copies are readable in the temporary folder while in use. Docker keeps that
  folder in memory; elsewhere set `TMPDIR`. Copies left by a crash are removed after an hour. Memory can still be
  swapped to disk unless the server's swap is off or encrypted.
- Formatting instructions, saved formats, names and email addresses of accounts are stored as plain text.
- Somebody who can write to the disk could put back an older result of the same document. It would still be the owner's own.
- Run `rotate-keys` at a quiet moment: a correction saved in the same instant could be replaced by the previous result.
- Not supported: PDF and old .doc uploads, columns, watermarks, automatic heading numbers.

## 6. Growing it

1. **Several servers:** replace `ThreadQueue` with a shared queue, `RateLimiter` with Redis, and `FileStorage` with
   S3. Each is a single class.
2. **Payments:** add a `billing` package (Paystack checkout plus a signature-checked webhook) and check the balance
   in `JobService.check_quota`.
3. **A new setting:** add a field to `FormatSpec`, a rule to `RuleInterpreter`, its effect in the engine, and a test.

## 7. Sprint record

| Sprint | Delivered | Notable problems found by testing |
|---|---|---|
| 1 | Specification and interpreter | "Times New **Roman**" read as Roman numerals; "others 1 inch" ignored |
| 2 | Engine | Bold lost on captions; "2.5 million people" taken for a heading |
| 3 | Accounts, API, security | Warning during account deletion |
| 4 | Interface | Page previews stretched on phones |
| 5 | Packaging and documentation | See the test suite |
| 6 | Second review, hostile testing | "Don't justify" justified the text; "increase the line spacing" enlarged the font; "abstract in single spacing" changed the whole document; `**class**es` made the app refuse the document; crafted text could hold the server for seconds; two corrections sent together could both run |

### Second phase: data cleaning and letters

| Sprint | Delivered | Notable problems found by testing |
|---|---|---|
| 1 | Shared job system (`app/jobs`), safe error logs, GitHub Actions | Database errors repeated user data; the web server printed full error messages even though the app handled them; two tests depended on the computer (footer text order, a 30-second wait) |
| 2 | AES-256-GCM for files, names and reports; master key commands; fingerprints | After the upgrade, SQLite's side file still held the old readable names; one damaged row would have blocked the clean-up of everybody's files |

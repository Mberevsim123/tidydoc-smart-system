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
| R10 | Share limits and jobs between servers; lose nothing when Redis stops | `test_redis.py`, with two real servers and a real worker |
| R11 | Read data files without changing or losing a value | `test_data_reading.py` |
| R12 | Score data quality honestly; deleting difficult data never pays off | `test_data_quality.py` |
| R8 | Keep what users write out of the logs | the last group of tests in `test_jobs.py` |
| R9 | Keep stored files and private texts unreadable without the master key, and refuse changed ones | `test_encryption.py` |

## 2. Structure

```
app/
  spec/        what the user wants     models.py, interpreter.py, assisted.py (optional AI)
  engine/      how it is done          readers > cleaner > structure > styler > layout > contents > integrity
               pipeline.py runs them in order; renderer.py drives LibreOffice
  jobs/        the life of any job     service.py (accept, hand over, expire), runner.py (background work),
               shared by all features  queue.py, redis_queue.py, storage.py, models.py, rotation.py
  documents/   the formatting feature  validation.py, service.py, router.py
  data/        the data cleaning feature   validation.py, service.py, router.py, presenting.py (what screens show)
    engine/      reader > schema > session (checks/ and profiles/) > quality > writer, training
                 values.py reads single values, kinds.py knows each type of column
  letters/     the letter feature     service.py, router.py, letterheads.py (saved letterheads)
    engine/      arranger (sorts pasted text) > composer (lays it out), letterhead.py, template.py
      templates/   one JSON file per type of letter
  accounts/    who you are, what you may do
  core/        settings, database, middleware, rate limits, keys.py, crypto.py, columns.py (encrypted columns)
  web/static/  the interface (no build step)
  assembly.py  builds the parts, for both the web server and the worker
  main.py      the web server
  worker.py    does queued jobs in separate processes
```

Dependencies point one way: `documents` uses `jobs` and `engine`, `engine` uses `spec`, and `spec` knows nothing else.
`jobs` does not know which features exist. `test_dependencies_point_one_way` checks this.
The engine has no idea that a web server exists, so it can be reused in a bot or a command-line tool.

A feature joins the job system by extending two classes: `JobRecord` (its table) and `JobService` (how to accept a
request, and `work()`, which does the job and returns files and column values). Queueing, ownership, quotas, expiry,
resuming after a restart and deletion are inherited. `test_jobs.py` proves it with a made-up feature.

`FormatSpec` is the contract in the middle. The interpreter only produces one; the engine only consumes one.

### How a data file is read

- Every value is kept as text, exactly as written. Types are worked out afterwards and never stored back into the cells.
- Every row gets a permanent number. Rows that are not data (empty rows, titles above the table) are listed in
  `Table.skipped` with their row number and reason.
- The header is the first row about as wide as the table whose cells look like names, not data. A list of plain words
  without a header looks the same as one with a header, so the user can correct this (`has_header`).
- Excel stores a phone number as a number. If the cell format is `00000000000`, the leading zeros are put back, because
  that is what the user sees in Excel. Numbers of 16 digits or more are reported: Excel has already lost their end.
- Formulas are never run. Their last saved result is used, and formulas without one are counted.
- A date such as 03/04/2026 keeps both readings. The column settles it only if all its clear dates agree on one order.

### The Data quality score

It measures whether data is **complete, valid, consistent and unique**, not whether each fact is true.
With N cells and R rows in the original table:

| Measure | Formula | Weight |
|---|---|---|
| Completeness | 100 x (1 - missing cells / N) | 0.35 |
| Validity | 100 x (1 - invalid cells / N) | 0.30 |
| Consistency | 100 x (1 - inconsistent cells / N) | 0.20 |
| Uniqueness | 100 x (1 - repeated rows / R) | 0.15 |

- **Missing:** blank, or a word that means empty (`N/A`, `nil`, `-`). Blank cells in optional columns are not missing.
- **Invalid:** impossible for its column: 31/02/2026, `8.03E+09` as a phone number, `#REF!`, `5k` as an amount.
- **Inconsistent:** readable, but not written like most of its column, with untidy spaces, or a date with two readings.
- **Repeated:** the same as an earlier row, or using its unique number again.

A cell counts once at most. Scores are rounded down, so 100 means that nothing at all was found.

*Why deleting never pays off.* After cleaning, the score is still measured against the original table. A value that was
there and is gone counts as missing, even in an optional column. A row removed without an accepted reason counts as missing
entirely. Both still take part in every comparison, so nothing else changes. Missing has the highest weight, so replacing
any fault by a gap can only lower the score. `test_random_deletions_never_raise_the_score` tries this at random.

*Example* (`test_a_small_table_by_hand`): 5 rows and 4 columns with 2 missing, 2 invalid and 2 inconsistent cells and 1
repeated row give 90, 90, 90 and 80. Overall: 0.35 x 90 + 0.30 x 90 + 0.20 x 90 + 0.15 x 80 = 88.5.

### How a table is cleaned

`CleaningSession` works on a copy. It runs every check in `GENERAL_CHECKS`, makes the certain fixes, and repeats until no
certain fix is left. What remains is either a suggestion or unknown. Each check is one class with one method, `find`.

| Found | Certain: fixed and logged | Suggested: waits for the user | Unknown: flagged, value kept |
|---|---|---|---|
| Text | Extra spaces, invisible characters | Broken letters, names in capitals | Damaged text and Excel errors |
| Empty words | `N/A`, `nil` in most columns | `None` in text; `-` and `nil` among numbers (could be zero) | Missing values |
| Categories, states | Capitals, known spellings of a state | A rare spelling close to a frequent one | Not a Nigerian state |
| Phones | One way of writing; first zero, if most of the column has it | First zero otherwise; `8.031234567E+09` | Digits gone, incomplete |
| Dates | Mixed styles become 2026-04-03, if the order is settled | Order not settled, two-digit years, Excel day numbers | Impossible, or both orders in one column |
| Amounts | Mixed styles become plain numbers, naira only | `5k` | Not a clear amount, far from the rest |
| Rows | Exact copy including its own unique number, in a table without money | Other copies, look-alike people, totals | One number on different rows |

- **Saying no is remembered** together with the value. The suggestion returns only if the value changes.
- **Undo** puts back the old values of one group. Later changes to the same cells were built on them and go too. The same
  check does not change those cells again.
- **Reconciliation** after every run replays the log on the original and compares every cell. Rows in must equal rows out
  plus removed rows, and no amount or row with an amount may change without approval. Otherwise `DoesNotBalance` stops the
  job. Its message names no values.
- **Look-alikes** are compared only inside small groups: same contact; or same start of the name and same first or last part
  of the phone number.

### Data profiles

A profile (`app/data/engine/profiles`) is one class: the column names that speak for it, what those columns mean, and its
extra checks. `suggest_profile` adds up the points of the names it finds; below 3 points the general profile is used. To
add "Hospital", write one class and add it to `PROFILES` (`test_a_new_profile_needs_one_class_and_no_engine_change`).

| Profile | Extra rules. All flag only, except where noted |
|---|---|
| Customers | Text that is not a name or an address; an address that ends with another state |
| Applicants | Periods that end before they start or overlap; graduation years; dates of birth; B.Sc. and BSc written alike (fixed) |
| Bank | Balance = previous balance + credit - debit, for each account, in either row order |
| Staff | Net = gross - deductions; pay below zero; one bank account for several staff; dates as above |
| Products | Price or quantity below zero; one code on several rows; kg and Kgs written alike (fixed) |

**Bank data is locked.** `BankProfile` locks every column except dates, and all rows. `CleaningSession` applies the lock to
what every check proposes: a locked value may be written differently (`₦5,000` and `5000`), nothing is suggested for it, and
no row can be removed. Typing another value is refused too. The reconciliation then proves it again from the log.

A fault found by a check with `counts_as_invalid`, such as a wrong balance, counts as an invalid cell in the score. It is
judged with deleted values put back, so deleting a value cannot hide the fault.

`privacy.shown` is the only way a value may reach a screen: account, card, BVN and NIN numbers keep their last four digits,
and so do long numbers inside text. `privacy.refuse_card_secrets` must run before a file is stored.

### From upload to download

1. The request checks the file, encrypts it and queues a job. No table is ever read inside a web request.
2. The worker reads the file, and keeps the table as `table.json`, so that later runs need not read the workbook again.
3. It restores the session from `state.json`, applies the decisions, runs all checks, reconciles, and writes the results.
   `state.json` names the revision it belongs to, so a run repeated after a crash does not apply the decisions twice.
4. The summary (encrypted, in the database) fills the screen. Single places are read from `items.json`, 20 at a time.
   Both are masked before they are stored.

Decisions stay in the browser until "Check again" sends them together with the revision they were made on. If the file
changed meanwhile, the answer is 409. What was said about single rows counts before what was said about their group.

**Exports.** In Excel files every text cell is stored as text, so nothing can run. In CSV files a cell that starts with
`=`, `+`, `-` or `@` gets an apostrophe, unless it is a number or a +234 phone number. Numbers and dates become real ones in
Excel where nothing is lost (at most 15 digits). Characters that Excel cannot store become a replacement mark there.

**Cards with security codes.** The check needs the whole table, so it runs in the worker: the encrypted upload exists for
the seconds until then, and is then deleted without having been shown to anyone. All sheets are checked, hidden ones too.

**Audit trail.** `audit_events` records uploaded, ready, failed, decided, downloaded and deleted, for documents and data.
Only whole numbers fit into `counts`, so a cell value cannot slip in. Events outlive the account and are removed after
`TIDYDOC_KEEP_AUDIT_DAYS`.

**No cache for summaries.** They are stored with the job in the database, which is as quick as Redis and cannot go stale.

### How a letter is made

1. **Types are data.** Each file in `app/letters/engine/templates` lists the fields of the form and the order of the blocks
   on the page. The form on the screen is built from the same file. To add a type, add a file: `test_a_new_type_is_only_data`
   proves that no code is needed. A file whose fields and layout do not match stops the server at the first use.
2. **Sorting pasted text** (`arranger.py`) uses fixed rules: the greeting divides the text, a date line divides sender and
   recipient, "Yours ..." near the end starts the close. Only labels such as "Subject:" are dropped. Whatever has no clear
   place stays in the message, and the user checks the form before anything is made.
3. **Layout** (`composer.py`). "Dear Sir" gets "Yours faithfully", a named person "Yours sincerely", unless the user
   writes a close. The sender's address and the close stand in the right half; every one of these choices can be changed.
4. **Blanks.** A missing required detail becomes its name in square brackets, marked yellow, and is listed above the preview.
   The date too: the button "Use today's date" is the user's decision.
5. **Check.** Every word of the form must be in the finished letter, or the job fails.

A **letterhead** is either details and a logo, drawn on the first page, or a Word file of which only the header, footer
and page settings of the first section are kept. Its text, comments, pictures, author and preview image are removed. Logos are
written again as new PNG files. Letterheads stay until their owner deletes them or the account; letters expire like
all files. TidyDoc offers no crests, seals, stamps or signatures, and the user confirms the right to use a letterhead. It
cannot recognise a crest in an uploaded picture.

### How a job survives

1. The request writes the job to the database, then puts a ticket (kind, id, revision) in the queue.
2. A worker claims the job with one `UPDATE`. A second worker with the same ticket finds nothing to claim.
3. While working, it pushes `attention_at` one minute ahead every 15 seconds.
4. Every 15 seconds each web server looks for jobs whose `attention_at` has passed: their worker died or their ticket was
   lost. They get a new ticket, at most three attempts in all.
5. A worker that was wrongly thought dead cannot save its result: the attempt number no longer matches.

### When Redis is down

| | What happens |
|---|---|
| Sign-in, sign-up, uploads, corrections | "Please try again shortly" (503 with `Retry-After`) |
| Viewing, downloading and deleting | Keep working |
| Cache | Skipped |
| Jobs already accepted | Stay in the database and continue when Redis is back |

## 3. Decisions and trade-offs

| Decision | Why | Cost |
|---|---|---|
| Rules read the instructions; AI is optional | Free, instant, same result every time, works offline | Unusual wording is reported as not understood unless AI is switched on |
| AI never sees the document | Privacy, and it cannot rewrite anyone's work | AI cannot help with detecting headings |
| Edit the uploaded Word file instead of rebuilding it | Pictures, equations, footnotes and links survive | More difficult XML work |
| All looks go into named Word styles | The author can adjust everything later in Word | Direct formatting in the text is dropped, except bold, italic and underline |
| Measure pages with LibreOffice | Contents lists are right on opening | LibreOffice and Word can break a page differently (see 5) |
| Server-side sessions, not JWT | Sign-out and password changes take effect at once | One small database read per request |
| Redis and RQ in production, threads and memory on a laptop | Several servers can share the work; development still starts with one command | Two versions of limiter, queue and cache, held to the same tests |
| The database, not Redis, is the record of truth for jobs | Redis can be wiped at any moment | Every worker first claims its job in the database |
| RQ tickets as JSON | RQ's default (pickle) would let anyone who can write to Redis run code on a worker | None worth noting |
| The rules' reading of instructions is not cached, AI answers are | The rules need about 2 ms | None worth noting |
| One table per feature, with shared columns from `JobRecord` | Formatting data did not have to move; each feature stays simple to query | A list of "everything I made" needs one query per feature |
| Log the kind and place of an error, never its message | Messages often quote the value that caused them | Faults are a little harder to investigate; LibreOffice's own error text is not kept |
| Each file has its own data key, sealed by the master key | Changing the master key rewrites 73 bytes of header per file, not the content | One more step to open a file |
| One master key per purpose is derived (HKDF) for files and for texts | A key never does two jobs | None worth noting |
| Encrypted columns name their column, not their row | They read and write like ordinary columns | Somebody who can write to the database could swap two names; files are bound to owner, job and file name |
| Letter layout is set on each paragraph, not in Word styles | An uploaded letterhead keeps its own styles untouched | Changing all paragraphs later in Word means selecting them |
| Sorting pasted letters uses rules, not AI | Private, instant, and the user sees and corrects the result | Unusual letters stay in the message field |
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
| A file that hangs LibreOffice or eats the memory | Separate process per job, time and memory limits, throw-away profile, whole process group killed; given up after three attempts |
| A document that tries to call out | In Docker, workers sit on a network without internet access |
| Abuse of uploads, corrections and downloads | Hourly limits per person and per address, shared by all servers; 429 with `Retry-After` |
| Redis read by somebody else | It holds ids, hashed names and encrypted cache entries only; password required, TLS required if it is on another machine |
| Stolen disk, backup or database | AES-256-GCM on every stored file, and on document names and reports. The key lives only in the environment |
| Changed, swapped, cut or planted files | Every 256 KB chunk is authenticated with its position, its owner, job and file name. A refusal is logged by `tidydoc.security` with ids only |
| A changed original | SHA-256 taken on arrival and compared after every run |
| Private data in the logs | Errors are logged by type and place only; database errors hide their values; unexpected errors never reach the web server's own log |
| Hostile workbooks | Real unpacked size measured, macros, document types and disguised encodings refused, outside links never loaded, formulas never run, rows, columns and cell length limited |
| Left-over private files | Deleted after 24 hours, on request, and with the account. Letterheads: on request and with the account |
| Hidden content in letterheads and logos | Word files pass the same checks as documents, and only header and footer are kept; logos are redrawn |

`pip-audit` reports CVE-2026-137940 in Pillow, which has no fixed release yet. It needs the `ImageMath` module, which
this app never uses: Pillow only reads picture sizes here. Upgrade when a fix is published.

Not included yet: email verification and self-service password reset (both need an email provider; until then use
`python -m app.cli reset-password`), two-factor sign-in, and a
network-isolated sandbox for LibreOffice. Sign-up reveals whether an email is already registered; this is
rate-limited.

### To check under the Nigeria Data Protection Act before launch

This is a list of questions for your adviser, not legal advice.

- Which lawful basis applies to your users' accounts, and to the customer data that they upload? For uploads you are probably
  a processor: do you need an agreement with each business?
- Must you register with the Nigeria Data Protection Commission, or appoint a data protection officer?
- Is an impact assessment needed, since files can hold BVN, NIN, salary and health data?
- Where are the server and its backups? Which rules apply if they are outside Nigeria?
- Does the privacy notice name the purpose, how long data is kept (24 hours; audit events 365 days), people's rights and a
  contact? The short notice on the upload page is only a start.
- Who tells the Commission and the people concerned about a breach, and within what time?
- How do you answer a request to see or delete data? Deleting an account removes files at once; audit events keep ids only.
- If the optional AI reading of instructions is switched on: it sends formatting instructions to that provider. Uploaded
  data is never sent.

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
- Signed-out visitors can make the server read an upload (up to the size limit) before it is refused. A proxy should limit
  connections per address.
- Without Redis, only one server process may run.
- The address-space limit for jobs works on Linux only. On macOS the worker shows the Redis address in the process list;
  use it there for development only.
- Two uploads sent in the same instant can pass the limit on active jobs by one.
- Uploads over 1 MB and LibreOffice's working copies are readable in the temporary folder while in use. Docker keeps that
  folder in memory; elsewhere set `TMPDIR`. Copies left by a crash are removed after an hour. Memory can still be
  swapped to disk unless the server's swap is off or encrypted.
- Formatting instructions, saved formats, names and email addresses of accounts are stored as plain text.
- Somebody who can write to the disk could put back an older result of the same document. It would still be the owner's own.
- Run `rotate-keys` at a quiet moment: a correction saved in the same instant could be replaced by the previous result.
- Data files: up to 200,000 rows, 200 columns and 4 million cells. Old `.xls` files are refused.
- A mostly empty file can still score above 60, because empty cells are not also invalid. Completeness shows the problem.
- 50,000 messy rows as CSV took 69 seconds from upload to finished files on the development Mac. Every "Check again" takes a
  similar time.
- Decisions not yet sent are lost if the page is closed. The browser warns first.
- Tested in Chrome only, not yet in Safari or Firefox, nor with a screen reader.
- A file exported twice, so that every row is there twice, gets suggestions, not automatic removal: its numbers are then no
  longer unique.
- Near-duplicate people are found only if the table has a name column and a phone or email column.
- The balance check needs a debit or credit column. One amount column with a type beside it is not followed yet.
- A statement whose accounts are mixed without an account column shows wrong balances.
- Secret numbers are recognised by their column name, or by ten or more digits inside text. A column with a meaningless name
  shows its numbers in full.
- The kind of a column is informed guesswork from its name and values.
- Letters: a letterhead that is typed into the page, and not into Word's header, is not recognised; the user is told how to
  move it. If an uploaded letterhead shows a different header on its first page, longer letters follow that too.
- A letter that is being written is lost if the page is reloaded. Nothing is stored before "Make my letter".
- Not supported: PDF and old .doc uploads, columns, watermarks, automatic heading numbers.

## 6. Growing it

1. **Several machines:** move SQLite to PostgreSQL and `FileStorage` to S3. Several processes on one machine already work.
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
| 3 | Redis limits, queue and cache; separate worker; jobs claimed in the database | RQ stores pickles by default; a worker stopped by its time limit would have left LibreOffice running; the search for private data in Redis first missed RQ's compressed entries |
| 4 | Data reader, column types, Data quality score | "marketing 2026" was read as a date in March; a shortcut for phone numbers accepted ranges that do not exist (0900, 0918); cells with only an invisible character did not count as empty |
| 5 | Cleaning checks, suggestions, change log, undo, reconciliation | "O'BRIEN" became "O'brien"; a phone slip in the last four digits was missed; the last pass was done twice (50,000 rows: 47 s, now 33 s) |
| 6 | Profiles for customers, applicants, bank, staff and products; locked bank data; masking; card rule | Following a long statement in the wrong row order never finished, because the possible balances kept growing; a lenient test hid that `named()` without kinds found nothing |
| 7 | Data API, review screens, downloads, AI training export, audit trail | "Check again" could finish so fast that nothing seemed to happen; an opened section stayed open for the next file |
| 8 | Letters: five types as data, sorting of pasted text, letterheads, API and screens | `rotate-keys` did not know the tables of sprint 7, so cleaned files would have stayed on the old key; "Thank you." inside a letter was taken for its close; a single "Enclosed" line could stand alone on the last page; memo values stood in the middle of the page |

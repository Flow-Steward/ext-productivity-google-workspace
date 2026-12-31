# Google Workspace

Google Workspace connects Gmail, Google Drive and Google Sheets to Flow Steward workflows. Search and read Gmail messages, retrieve attachments or the complete original email, list new messages across the whole mailbox, create labels and organize messages with them, change read or starred flags, move messages to trash, send email and send complete email files inside a thread. Search Drive files available to the app, download files or supported native exports, and upload workflow files to a selected folder. Read a Sheets range into a dataset, create a spreadsheet, replace a selected rectangle, append rows to a table or colour cells.

Combine these operations for invoice intake, document processing and reporting. Retrieve an email attachment, extract its contents in another step, save the resulting document to Drive and append records to Sheets. Every step selects a compatible project connection, allowing several accounts to participate in a workflow.

Setup requires your own Google Cloud OAuth web application, enabled service APIs and the Flow Steward redirect URI. Authorize Gmail, Drive and Sheets separately; optional Google Picker configuration enables interactive file selection. File access follows each account's authorization. The extension covers these specific operations rather than every Workspace feature: composing attachments from separate files, Drive sharing and spreadsheet formatting beyond cell colours and bold are outside its scope. Sheets writes store values as data, including formula-looking strings.

## Connection model

This is extension version 0.6.0. It requires Flow Steward Core 0.9.24 or later. OAuth configuration and every authorization are project-scoped.
`google_gmail_account`, `google_drive_account`, and `google_sheets_account` are
separate connections with separate tokens and grants. No default Google account exists:
every workflow operation requires an explicit compatible connection.

The runtime uses only the public `flowsteward_extension_sdk`. Gmail, Drive, and Sheets
live in separate extension-local packages so the bundle can move to its own repository
without importing Flow Steward Core implementation modules.

Logo: `icon.png` (the official Google Workspace suite wordmark; PNG, 512x512), next to `extension.yaml`.

## Requirements

This release speaks the host contract `extension_host_v2` with its final
execution scope (`group_id`, `for_each_id`, `step_id`, `step_execution_id`)
and is built on `flowsteward-extension-sdk` 0.4.0. A request with another
contract, a missing scope key, or both a Group and a For each as its owner is
refused before OAuth, an artifact or Google is touched. Install it on a Flow
Steward Core that speaks this contract; an older Core does not run it.

## Google Cloud and Flow Steward setup

1. Create or select one Google Cloud project. Configure its OAuth consent screen for
   the intended Internal or External audience and add test users where applicable.
2. Enable Gmail API, Google Drive API, Google Sheets API, and Google Picker API for
   the services you intend to offer.
3. Create one OAuth 2.0 Client ID of type **Web application**. Add the exact trusted
   Flow Steward callback URL as an authorized redirect URI. Add the exact trusted
   public HTTPS origin as an authorized JavaScript origin; only explicit loopback
   HTTP development is supported.
4. Create a browser API key restricted to Google Picker API and the exact authorized
   JavaScript origin. Copy the numeric Cloud project number as Picker App ID. The
   Picker API key is browser-visible non-secret configuration: restrict it in Google
   Cloud, but do not treat it as an encrypted credential.
5. On this extension's **Setup guide** tab for the selected project, save Client ID
   and Client Secret together. Picker API key, App ID, and browser origin are optional
   and needed only for the Drive and Sheets Picker shortcut.
6. A personal `gmail.com` owner can create this Web application client in their own
   Google Cloud project and enter its credentials in this extension Setup form. In a
   managed domain, review **Security → Access and data control → API controls** and
   allow the OAuth Client ID for the required organizational units when policy requires
   administrator approval.

Never put a Client Secret, access token, refresh token, authorization code, or OAuth
state in a manifest, workflow, log, issue, or support message. The browser-visible
Picker API key belongs only in the extension Setup form and must remain restricted to
its API and trusted origins.

### Verification and restricted data

`https://www.googleapis.com/auth/gmail.modify` is a Google Restricted scope. A
server-side deployment that stores or transmits restricted Gmail data may require
OAuth verification and a security assessment. Testing mode is limited to configured
test users and its grants expire; it is not a production deployment mode. Internal,
development, personal, and limited-use cases still have to follow Google's current
eligibility rules and the Google API Services User Data Policy.

New or reauthorized accounts request `openid` and Google's canonical
`https://www.googleapis.com/auth/userinfo.email` scope for stable Google subject
matching. Service access is incremental:

- Gmail requests `https://www.googleapis.com/auth/gmail.modify` and, for sending,
  `https://www.googleapis.com/auth/gmail.send`. `gmail.send` is an optional connection
  scope: only **Send email** and **Send complete email file** require it, so a connection authorized before 0.5.0 keeps
  working for every other Gmail operation. Reconnect such a connection and allow sending
  before a workflow uses either of them.
- Drive and Sheets share only `https://www.googleapis.com/auth/drive.file`.
- No broad Drive, `spreadsheets`, or combined browser scope is requested.

The extension declares three closed authorization intents: `gmail_connect`,
`drive_connect`, and `sheets_connect`. Each starts a separate consent flow with
`include_granted_scopes=false`; the UI never promises or requests a combined Gmail and
Drive consent. The frontend never submits raw scopes, endpoints, prompts, or login
hints. A reauthorization may preserve an existing refresh token when Google returns no
replacement. The browser Picker token exists only in memory and is never sent to the
extension runtime or persisted.

## Accounts and lifecycle

Personal Gmail and licensed Workspace mailboxes are supported subject to consent and
domain policy. An alias is the same primary mailbox; a Google Group without a usable
licensed Gmail mailbox is not a connectable account. Google subject is the durable
identity after identity scopes have been granted. Gmail, Drive, and Sheets remain
separate project-scoped connections and may resolve to the same Google identity;
another project manages its connections independently.

**Connect** starts authorization for the selected service type; the connection becomes
visible only after a successful code exchange. Reconnect reuses that connection and
uses `consent select_account`; a preserved email may be a hint but the user can choose
another account. Disconnect clears local access/refresh tokens, refs, OAuth states,
sessions, and runtime access while retaining recognizable email, subject, and service
choices. One account's lifecycle never changes another account.

A successful OAuth callback commits before the extension-owned post-commit identity
verification action runs through the normal runtime. Gmail, Drive, and Sheets connections can use
the same verified Google subject; individual resource access is checked by the relevant
runtime operation. A connected Gmail row exposes **Test** through the extension-owned
`test_connection` action; Drive and Sheets do not declare that Gmail-only control.
A temporary provider failure may leave a connected service degraded but usable;
disabled, disconnected, authorization-required, or unavailable services fail before
token refresh or network access.

Ordinary extension **Disable** preserves connections, grants, installation Client
credentials, and Picker credentials, while invalidating sessions and pending OAuth
flows. Confirmed **Uninstall** stops runtime access, removes local connection OAuth
state and secrets even if best-effort remote revoke fails, deletes the encrypted
Client Secret, clears browser-visible Picker configuration plus Client ID and Picker
App ID, and retains
recognizable orphan workflow definitions. It never deletes remote mail, files, or
spreadsheets.

## Workflow operations

Every step explicitly selects one compatible account. Picker is the interactive path
for files, folders, and spreadsheets; typed upstream IDs remain available for dynamic
workflows. Picker works with My Drive and Shared Drive resources visible to the
selected account and the `drive.file` grant.

When the Picker cannot start, the error names the cause: the host passed an empty
OAuth configuration, which fields (by name) are missing, a non-numeric Picker App ID,
or an origin that is not a bare HTTPS origin. The same diagnosis goes to the extension
log without any configuration value. A rejected Drive or Sheets request reports the
HTTP status and Google's `error.status` and `error.message` (keys, tokens and URLs
removed, length capped); a 403 or 404 adds that a `drive.file` file must first be
granted through the Picker.

The Picker's Google sign-in request always ends. Flow Steward pages use the
`same-origin-allow-popups` opener policy, so Google sign-in cannot always tell when its
popup is closed; after 120 seconds without an answer the request fails with
`google_picker_authorization_timeout` and the Picker button can be used again. When
Google does report the outcome, the request fails at once:
`google_picker_authorization_cancelled` (popup closed), `google_picker_popup_blocked`
(popup could not open) or `google_picker_authorization_failed`. A late answer after the
request has ended is ignored.

Drive exposes exactly:

- `search_drive_files` — one bounded metadata page with a filter-bound opaque cursor;
- `download_drive_file` — streams a binary file or explicit supported native export
  into an artifact grant; and
- `upload_drive_file` — streams one owned artifact into a selected folder with
  idempotent create reconciliation.

Sheets exposes exactly:

- `read_google_sheet` — reads one exact sheet selector and relative A1 range into an
  NDJSON dataset grant;
- `write_google_sheet` — creates a spreadsheet, clears and overwrites a range, or
  updates only the supplied cells from `start_cell`. Use `mode: update`,
  `start_cell: B2` and `inline_rows: [["Done"]]` to change a single status cell.
- `append_google_sheet_rows` — appends after one selected table using a stable chunk
  marker.

- `transition_google_sheet_row`: claim a `Ready` row for processing and mark the
  claimed row `Done` after success, including after sorting whole rows.
- `format_google_sheet_range` (**Format sheet cells**) — sets the background colour,
  text colour or bold style of one A1 range, or resets its formatting. See
  [Format sheet cells](#format-sheet-cells).

Sheets writes use `RAW`, so formula-looking strings are stored as data rather than
being evaluated through `USER_ENTERED`. Reads cap preview at 100 rows. Full reads are
bounded by 100,000 rows, 1,000,000 cells, 200 MiB, and the smaller signed grant.
Drive file transfer defaults to 200 MiB and is bounded by the smaller signed artifact
grant. Operators may change the shared producer/consumer ceiling with
`FS_EXTENSION_ARTIFACT_MAX_BYTES`. Resumable Drive uploads use 8 MiB chunks and a
300-second default operation deadline; `FS_EXTENSION_OPERATION_TIMEOUT_SECONDS`
changes that deadline while the host retains bounded reconciliation headroom. Serialized
Sheets value batches are at most 2 MiB. File and dataset bodies never enter subprocess
JSON or workflow state.

### Scheduled processing without an ID column

Use **Claim or complete a Google Sheet row** with a bounded table range that
includes the header and all rows that can be sorted, for example `A1:D100`.
Give both steps the same tab, range, and status column.

1. Scan for `Ready` rows and pass a candidate status cell such as `B2` to
   `mode: claim`. The action conditionally replaces `Ready` with a unique
   `Processing [FS …]` value in that cell. If `changed` is false, skip the
   candidate. Process the `row` returned by the action so the data always
   belongs to the row that was actually claimed.
2. On success, pass the returned `claim_marker` to `mode: complete`. Google
   Sheets replaces the exact marker in the status column with `Done`. The
   status cell can move with its row during a sort.

Sort the complete table rows, including their status cells, and keep the header
outside the sort. Leave processing markers unchanged until the workflow
completes. Allow the temporary value in status validation if the column uses a
dropdown. A failed business step leaves its claim visible for investigation.
Return that status to `Ready` only after determining that the row can safely be
retried.

### Format sheet cells

**Format sheet cells** (`format_google_sheet_range`) changes the look of one range on a
selected sheet, for example to colour a row red when sending an email for it failed. It
sends one Google Sheets `spreadsheets.batchUpdate` request with a single `repeatCell`
request and needs no scope beyond `drive.file`, so it works on any spreadsheet created by
the app or selected with Google Picker.

- Select the spreadsheet like **Write Google Sheet** does, and exactly one of `sheet_id`
  (the `gid` number in the sheet URL) or `sheet_title`.
- `range` is an A1 range without a sheet name: `A20:Q20` (cells), `20:20` (the whole row
  20), `A:C` (whole columns), `A2:Q` (columns A to Q from row 2 down) or one cell such as
  `B3`. A sheet-qualified range (`Sheet1!A1`), `$` anchors, reversed bounds or a range
  beyond the sheet's grid is refused with `invalid_payload`.
- `background_color` and `text_color` take hex `#RRGGBB` values (an empty value counts
  as not given); `bold` takes true or false. Colours are written to both the RGB and the
  colour-style fields, so a theme colour set in the Sheets UI does not override them. Only the properties you give are changed: the other formatting of the cells stays.
- `clear_format: true` resets all formatting of the range; colours and bold given in the
  same step are then applied on the cleared cells.
- Give at least one of `background_color`, `text_color`, `bold` or `clear_format`.
- Example: colour row 20 red with `range: "20:20"` and `background_color: "#F4CCCC"`.
- The result contains `spreadsheet_id`, `sheet_id` and the normalized `range`.

Formatting is an external effect: a workflow test run validates the inputs and returns
`external_effect_status: suppressed` without contacting Google. Applying the same
formatting again gives the same result, so a `timeout_unknown` answer can be retried
safely.

### Send email

**Send email** (`send_gmail_message`) sends one new email from the selected Gmail account
through the Gmail API `users.messages.send` method. Gmail sets the sender to the connected
account and keeps a copy in its Sent folder.

- `to` is a JSON array of addresses, such as `["customer@example.com"]` or
  `["Ann Lee <ann@example.com>"]`; `cc` and `bcc` are optional arrays. One address per
  item. An address gets one copy: a repeat is dropped, and an address already in `to`
  is dropped from `cc` and `bcc` (one in `cc` from `bcc`). At most 100 distinct recipients
  in total. Addresses must be ASCII; write an internationalized domain in punycode (`xn--`).
- `reply_to` is an optional single address.
- `subject` (up to 500 characters) and `text_body` are required. An optional `html_body`
  adds an HTML version; mail clients that show HTML display it instead of the text. A blank
  `html_body` is ignored.
- Address and subject values must not contain line breaks (including U+2028 and U+2029)
  or control characters, so a mapped value cannot add email headers. The encoded email is
  limited to 5 MiB. This step sends no attachments and always starts a new thread; use
  **Send complete email file** for both.
- The result contains Gmail's `message_id` and `thread_id`.

Sending is an external effect that cannot be undone. A workflow test run validates the
inputs and returns `external_effect_status: suppressed` with empty IDs; it never sends.
If Gmail does not answer in time, the result is `timeout_unknown`: the email may have been
sent, so check the Sent folder before running the step again. Flow Steward refuses a
connection without the `gmail.send` grant before the step runs; if Google rejects the
grant, the step fails with `authorization_required`. In both cases reconnect the account
on the **Gmail** tab and allow Flow Steward to send email.

### Work with complete emails

**Read Gmail message** returns the common headers, including `rfc_message_id`,
`in_reply_to` and `references`, the text and the attachment list. When a step needs
everything, use the original instead.

**Download original email** (`get_raw_message`) saves the message exactly as Gmail stores
it, every header and attachment of any type included, to an `.eml` file
(`email_artifact_handle`, up to 70 MiB). It also returns `thread_id`, `label_ids`,
`history_id`, `internal_date`, `size_bytes` and `sha256`. Treat attachments inside it as
untrusted files: their types are not checked.

**Send complete email file** (`send_raw_message`) sends one `.eml` file from an earlier step
as it is, attachments included.

- The file needs at least one recipient in `To`, `Cc` or `Bcc`. Gmail sets the sender to the
  connected account or one of its send-as addresses.
- The limit is 35 MiB (36,700,160 bytes) for the whole file, the maximum of the Gmail API.
  Attachments grow by about a third when they are encoded into an email. A receiving mail
  server may accept less.
- To reply in a thread, pass its `thread_id` and give the email the headers Gmail asks for:
  `In-Reply-To` with the `rfc_message_id` of the message you answer, `References` with that
  message's `references` followed by its `rfc_message_id`, and the same `Subject`. Compare the
  returned `thread_id` with the one you passed: Gmail starts a new thread when they do not
  match.
- The same connection grant, test-run behaviour and `timeout_unknown` result apply as for
  **Send email**. After `timeout_unknown`, check the Sent folder before sending again.

### List mailbox changes

**List mailbox changes** (`list_mailbox_changes`) returns the messages added anywhere in the
mailbox since a saved position: Inbox, Sent, archived, spam and drafts. Each item has
`message_id`, `thread_id` and `label_ids`, so a workflow can keep only the labels it needs.

1. Take the first `history_id` from **Test Gmail connection** and store it.
2. On each run pass the stored `history_id`. While `next_cursor` is not empty, call the step
   again with the same `history_id` and `limit` and that cursor.
3. After the last page, store the returned `history_id`. Until then the step returns the
   position you passed, so storing it early repeats messages and never skips them.
4. If `history_expired` is true, Gmail no longer keeps changes since that position. It
   usually keeps at least a week of them, but sometimes only a few hours. Search the mailbox for the gap and continue from the returned
   `history_id`, which was read before your search.

A message can be listed twice, and one deleted in the meantime answers `message_not_found`
when it is read, so process by `message_id`.

### Labels

**Create Gmail label** (`create_label`) creates a label, or returns the existing one with
`created: false`. **Add or remove Gmail labels** (`modify_message_labels`) adds labels,
removes labels, or both, on up to 100 messages; neither side needs the other. Besides your own
labels it accepts `INBOX`, `UNREAD`, `STARRED`, `IMPORTANT`, `SPAM`, `TRASH` and the
`CATEGORY_` labels. Gmail manages `SENT` and `DRAFT` itself.

### New Gmail email trigger

1. Connect a Gmail account in the **Gmail** tab.
2. Open **Gmail triggers** and select the account. In an enabled workflow, add one of these triggers:
   - **New Gmail email: one account** starts the workflow for a single account. Select the account in the list. An older Flow Steward release shows a text field instead: enter the connection ID displayed on the tab.
   - **New Gmail email: all accounts** starts the workflow for every Gmail account that is on, including accounts you turn on later.

   Leave the sender blank to accept mail from any sender. One of the two is enough for a workflow: **all accounts** already includes every single account.
3. On **Gmail triggers**, select **On** and save. Select **Off** and save to stop checking the account.

The trigger is off for each connection until you enable it. Flow Steward checks
Gmail roughly once a minute. Its first check establishes the starting position.
Mail from before that check or while disabled is skipped. Messages removed from
the Inbox before processing are skipped as well. If Gmail expires the saved
history position, Flow Steward checks the Inbox for messages since its last
checkpoint and then resumes checking history.

A step always uses the connection selected in it. In a workflow that listens to several
accounts, branch on `connection_id` with a **Switch** and use one Gmail step per account.

Each event provides the connection ID, message ID, thread ID, sender, subject
and received time. Pass the message ID to **Read Gmail message** with the same
connection to retrieve the body and attachment metadata.

Gmail behavior remains compatible: multiple mailbox connections are explicit, search
preserves provider order, cursor contents are never logged, labels retain Gmail
semantics, read state is not a processed marker, and decoded attachments remain
artifact-only with a 20 MiB policy ceiling.

## Deliberate non-goals

This release provides no generic Google API or raw HTTP operation, Drive sharing or
permission management, Sheets formatting beyond cell colours and bold (borders,
number formats, conditional formatting, merges), formula execution, Apps Script, hidden
history/snapshot behavior, or generic file conversion. CSV/XLSX/JSON/Parquet
transformation belongs to the tabular/data plane, not this extension.

## Official Google references

- [OAuth 2.0 web-server flow](https://developers.google.com/identity/protocols/oauth2/web-server)
- [Configure OAuth consent](https://developers.google.com/workspace/guides/configure-oauth-consent)
- [Gmail API scopes](https://developers.google.com/workspace/gmail/api/auth/scopes)
- [Drive API scopes](https://developers.google.com/workspace/drive/api/guides/api-specific-auth)
- [Google Sheets API scopes](https://developers.google.com/workspace/sheets/api/scopes)
- [Google Picker overview](https://developers.google.com/workspace/drive/picker/guides/overview)
- [Google Picker setup](https://developers.google.com/workspace/drive/picker/guides/web-picker)
- [Control Workspace app access](https://support.google.com/a/answer/7281227)
- [OAuth app verification](https://support.google.com/cloud/answer/13463073)
- [Restricted Gmail scopes](https://support.google.com/cloud/answer/13464325)
- [Security assessment requirements](https://support.google.com/cloud/answer/13465431)

Logo sources and attribution: [BRANDING.md](BRANDING.md).

## Workflow action guide

See [Workflow actions](docs/workflow-actions.md) for connection setup, input formats, results and practical examples.

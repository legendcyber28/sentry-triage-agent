import json, random, sqlite3, os
random.seed(7)

KB = [
 ("kb-001","Reset a forgotten password","account","To reset a password, open the sign-in page and choose Forgot password. We email a single-use link valid for 30 minutes. If the email does not arrive, check spam, then confirm the address on the account matches. Admins can trigger a reset from Settings > Members > Reset credentials. SSO accounts cannot use password reset; they must sign in through the identity provider."),
 ("kb-002","SSO login loops back to the sign-in page","sso","An SSO loop almost always means the NameID sent by the identity provider does not match the account email. Check the SAML assertion for the NameID format and value. Also confirm the ACS URL and entity ID in the IdP match the values under Settings > Authentication. Clock skew above five minutes breaks assertion validity, so verify NTP on the IdP."),
 ("kb-003","SCIM provisioning stops syncing new users","sso","SCIM sync failures show under Settings > Directory Sync > Activity. The most common cause is an expired bearer token after an IdP admin rotation. Regenerate the token in the IdP and paste it back into the directory connector. Deactivated users are not deleted, they are suspended, so re-activation restores access without re-provisioning."),
 ("kb-004","Sync stuck at 99 percent","sync","A sync that sits at 99 percent is usually waiting on a single large attachment. Open Settings > Sync > Queue to see the item. Files over 100 MB are skipped by default on the Starter plan. If the queue shows a retry loop, disconnect and reconnect the connector; queued items resume from the last checkpoint."),
 ("kb-005","Duplicate records after reconnecting a connector","sync","Reconnecting a connector can create duplicates when the external ID mapping is lost. Merge duplicates from Settings > Data > Duplicates. To prevent recurrence, keep the same connector instance rather than creating a new one, and let the reconciliation job finish before editing records."),
 ("kb-006","API returns 429 rate limit errors","api","The default limit is 600 requests per minute per token. A 429 response includes a Retry-After header; honour it with exponential backoff. Bulk jobs should use the batch endpoint, which accepts 100 records per call and does not count against the per-record limit. Limits are per token, so separate tokens do not share a bucket."),
 ("kb-007","Webhook deliveries fail with 401","api","A 401 on webhook delivery means the signing secret used to verify the payload does not match. Rotate the secret under Settings > Webhooks and deploy it before the old one expires. We retry failed deliveries six times over 24 hours with backoff, then drop them; replay from the delivery log."),
 ("kb-008","Invoice shows the wrong billing country","billing","Billing country is set per account and drives tax. Change it under Settings > Billing > Tax details. Changing country mid-cycle does not re-issue past invoices; the next invoice uses the new country. VAT and GST numbers are validated against the country selected, so a mismatch blocks the change."),
 ("kb-009","Card declined but the plan still upgraded","billing","We upgrade immediately and retry the charge for three days. If all retries fail the workspace drops to read-only rather than downgrading, so no data is lost. Update the card under Settings > Billing and press Retry payment. Past-due workspaces keep API access for 14 days."),
 ("kb-010","Seat count higher than the number of active users","billing","Seats are counted on invited users as well as active ones. Pending invitations hold a seat for seven days. Remove pending invites under Settings > Members to release seats. Suspended users do not consume a seat but are counted until the next billing cycle."),
 ("kb-011","Export times out for large workspaces","data","Exports over 500 thousand rows run asynchronously. Start the export, then download from Settings > Data > Exports when the email arrives. Splitting by date range is faster than exporting everything. CSV exports are capped at 2 GB; use the parquet option above that."),
 ("kb-012","Deleted records come back after a restore","data","Restores replay the last 24 hours of change log, which can reintroduce records deleted in that window. Delete them again after the restore completes. Soft-deleted records are kept for 30 days, so a restore can also revive them."),
 ("kb-013","Mobile app shows stale data","mobile","The mobile client caches aggressively for battery. Pull to refresh, or sign out and back in to clear the cache. If only one user is affected, check whether they are on a workspace subdomain that redirects. Version 4.2 and older had a cache bug fixed in 4.3."),
 ("kb-014","Notifications not arriving by email","notifications","Email notifications require a verified domain if you send from your own address. Check Settings > Notifications > Delivery log for bounces. Corporate mail filters often quarantine our sender; ask the admin to allow the sending domain. In-app notifications are unaffected."),
 ("kb-015","Two-factor authentication reset request","account","Only a workspace owner can reset another user's second factor. Owners go to Settings > Members, open the user, and choose Reset 2FA. The user then re-enrols on next sign-in. If the owner is locked out, identity verification through support is required."),
 ("kb-016","Audit log missing events","security","The audit log retains 90 days on Business and 12 months on Enterprise. Events from API tokens appear under the token's name, not the user's. If an expected event is missing, confirm the action happened in this workspace rather than a child workspace."),
 ("kb-017","IP allowlist blocks the office network","security","Allowlists accept CIDR ranges, not individual addresses with a typo. Add the office egress range, and remember that VPN egress differs from office egress. A blocked user sees error code AUTH-403 with the observed IP in the message, which is the fastest way to get the right range."),
 ("kb-018","Custom domain shows a certificate warning","domains","A certificate warning after pointing a custom domain means DNS has not fully propagated or the CNAME points at the old host. Verify with a DNS lookup, then re-issue the certificate from Settings > Domains. Issuance takes up to 30 minutes and requires the CNAME to be in place first."),
 ("kb-019","Import from CSV maps the wrong columns","data","Column mapping is remembered per import profile. If a file has a different header order, choose New mapping rather than reusing the saved profile. Dates must be ISO 8601; ambiguous formats are rejected row by row and reported in the import summary."),
 ("kb-020","Search returns no results for known records","search","Search indexes lag writes by up to 60 seconds. Records excluded by permissions never appear, even for admins, if the search scope is the user's own access. Rebuild the index from Settings > Search if a record stays missing after a minute."),
 ("kb-021","Workspace transfer to a new owner","account","Ownership transfer needs the current owner to approve and the new owner to accept within seven days. Both must have 2FA enabled. Billing contact changes separately, under Billing, and does not follow ownership automatically."),
 ("kb-022","Trial ended before the team finished evaluating","billing","Trials can be extended once, by seven days, from Settings > Billing > Extend trial. Data is retained for 30 days after a trial ends. Extending does not change the plan limits, so a trial that hit the record cap stays capped."),
 ("kb-023","API key leaked in a public repository","security","Revoke the key first under Settings > API, then audit its usage in the request log. Keys cannot be scoped after creation, so create a replacement with the narrowest scopes needed. We do not notify on public exposure; revocation is immediate and irreversible."),
 ("kb-024","Slow dashboard loads for large accounts","performance","Dashboards over 50 widgets query on every load. Pin the date range and enable caching under Dashboard settings. Accounts above one million records should use the summary tables rather than live aggregation."),
 ("kb-025","Timezone wrong on scheduled reports","notifications","Scheduled reports use the workspace timezone, not the recipient's. Change it under Settings > General > Timezone. A report scheduled near midnight can appear a day early when the recipient is west of the workspace timezone."),
 ("kb-026","Attachment upload fails above 25 MB","sync","The direct upload path is capped at 25 MB. Larger files go through multipart upload, which the desktop client handles automatically but the API requires you to initiate. Proxy timeouts of 30 seconds are the usual cause of a failed multipart upload."),
 ("kb-027","Sandbox and production data are mixed","data","Sandbox workspaces are separate and never share records. Mixing happens when an API token from production is used against the sandbox host. Check the base URL in the client configuration; the sandbox host contains -sandbox."),
 ("kb-028","Bulk delete left orphaned child records","data","Deleting a parent record cascades to children within a minute. Orphans appear when the cascade is interrupted by a concurrent edit. Run the consistency check from Settings > Data > Tools to clean them up."),
 ("kb-029","Login fails after changing the account email","account","Changing the account email requires re-verification and signs out all sessions. Users who sign in with Google must re-consent. If the old address was an alias, remove it before the change or the sign-in page keeps offering it."),
 ("kb-030","Report totals do not match the source system","data","Totals differ when the source system counts deleted rows or uses a different currency conversion date. Our reports convert at the invoice date, not the payment date. Reconcile on record count first, then on amount."),
 ("kb-031","Webhook payload missing custom fields","api","Custom fields are included only when the webhook subscription lists them in the field selector. Adding a field later does not backfill past deliveries. Payload size is capped at 256 KB; larger payloads are truncated with a flag."),
 ("kb-032","Mobile push notifications duplicated","mobile","Duplicates come from two devices registered to the same user with push enabled on both. Remove the stale device under Settings > Security > Devices. iOS focus modes can also delay rather than duplicate, so check the device list first."),
 ("kb-033","Billing address change rejected","billing","Address changes are validated against the postal code format for the selected country. A PO box is rejected for countries that require a street address for tax purposes. Try the tax details form rather than the general address form."),
 ("kb-034","Data retention policy not applied","security","Retention rules run nightly at 02:00 UTC. A rule added today applies at the next run. Rules never delete records under legal hold; check the hold list before assuming a rule failed."),
 ("kb-035","SAML metadata refresh breaks sign-in","sso","Refreshing metadata can change the signing certificate. Upload the new certificate before the old one expires, and keep both valid during the overlap. A broken sign-in right after a refresh usually means only one certificate is present."),
 ("kb-036","CSV export has garbled characters","data","Excel assumes the system codepage unless the file starts with a byte order mark. Choose the Excel-compatible export, which adds the BOM. UTF-8 without BOM is correct for programmatic use."),
 ("kb-037","User cannot see a shared folder","permissions","Folder sharing grants access to the folder, not to records that were moved into it before the share. Re-apply permissions from the folder's Access tab. Inherited permissions are shown in grey and cannot be edited at the record level."),
 ("kb-038","API pagination returns duplicates","api","Cursor pagination is stable; offset pagination is not, because records shift while you page. Switch to the cursor parameter. Duplicates also appear when the sort field is not unique; add id as a tiebreaker."),
 ("kb-039","Workspace slow after importing 200k records","performance","Large imports leave the search index and summary tables behind. Trigger a reindex and let the summary job run overnight. API latency is usually unaffected; dashboard latency is not."),
 ("kb-040","Error 500 when saving a record with an emoji","data","Some database collations reject four-byte characters. Emoji are supported on workspaces created after 2024. On older workspaces, the workaround is to store the text in a long-text field rather than a short-text field."),
]

TICKETS = [
 ("Help, I can't get into my account","I changed my password yesterday and now the sign-in page says my password is wrong. I've tried three times. Can you reset it? I'm the workspace owner.","mira.k@northwind-labs.com"),
 ("SSO keeps bouncing me back to login","Since this morning our team signs in with Okta and it just loops. It worked yesterday. We didn't change anything on our side.","dev.ops@arborhealth.io"),
 ("New hires not showing up","We add people in Okta and they don't appear in the workspace any more. The last one that worked was on Monday.","it@lumen-partners.com"),
 ("Sync has been at 99% for two hours","Our Google Drive connector has been stuck at 99% since about 9am. Is it safe to disconnect? We have a client call at 4.","ops@brightpath.co"),
 ("Everything got duplicated","After we reconnected the connector last week we have two of every record. This is a mess in reporting.","data@ridgeway.group"),
 ("429 errors on our nightly job","Our nightly export started failing with 429. We call the API about 900 times a minute. Do we need a higher plan?","eng@quarrysystems.com"),
 ("Webhooks suddenly 401","Our endpoint started rejecting your webhooks with 401 today. Nothing changed on our side. We're losing events.","platform@hexaflow.dev"),
 ("Invoice has the wrong country","Our invoice shows Ireland but we're registered in the Netherlands. Our VAT number won't validate either.","finance@delftworks.nl"),
 ("Card was declined but we got upgraded","Our card was declined for the annual plan, but the workspace shows the new plan. Are we going to be charged twice?","admin@stonebridge.io"),
 ("We're paying for more seats than we use","The bill says 40 seats. We have 28 people. Can you check?","ops@calderandco.com"),
 ("Export never finishes","Trying to export all records for an audit and it just spins. We have about 700k records.","audit@meridian-bank.example"),
 ("Deleted records reappeared","We deleted 200 test records, restored a backup for an unrelated reason, and now the test records are back in reports.","qa@nimbusworks.com"),
 ("Mobile app shows yesterday's data","On my phone the dashboard is a day behind. On desktop it's fine. Cleared cache twice.","sarah@fernhill.studio"),
 ("We stopped getting email notifications","No one on the team has had an email notification in two days. In-app ones work.","team@oakandpine.co"),
 ("Locked out, lost my 2FA phone","I replaced my phone and didn't move the authenticator. I'm the owner. How do I get back in?","owner@tidewatercpa.com"),
 ("Audit log doesn't show who deleted the record","We had a record deleted last Tuesday and the audit log shows nothing. We need this for compliance.","security@vantagegrid.com"),
 ("Office IP blocked after VPN change","Since we switched VPN providers the whole office gets AUTH-403.","it@kestrelgroup.com"),
 ("Custom domain shows a certificate error","We pointed app.ourdomain.com at you and browsers warn about the certificate.","web@larkspurhq.com"),
 ("CSV import put data in the wrong fields","Imported 4,000 contacts and the phone numbers ended up in the notes column.","ops@mapleandmain.com"),
 ("Search can't find records we know exist","Searching for a customer name returns nothing, but the record is there when I open it from the list.","support@trailheadco.com"),
 ("Transferring the workspace to our new CTO","Our CTO is taking over ownership. What's the process? The old owner has left the company.","hr@brackenridge.io"),
 ("Trial ended while we were still deciding","Our trial ended yesterday and we were two days from a decision. Can we get it back?","pmo@fairhaven.gov.example"),
 ("I think we leaked an API key","A developer committed a key to a public repo. It's deleted now but the key was live for a day.","cto@stackwell.dev"),
 ("Dashboards take 40 seconds to open","Since we crossed a million records the main dashboard is unusable.","analytics@northgate.co"),
 ("Scheduled report arrives a day early","The Monday report shows up Sunday night for our team in California.","ops@brightwater.io"),
 ("Uploads over 25 MB fail","Our design team can't attach large files. Anything over about 25 MB fails.","design@hollowtree.studio"),
 ("Test data is showing in production reports","We found sandbox records in a production report. This is alarming.","eng-lead@portside.dev"),
 ("Orphaned child records after a bulk delete","We deleted 50 parent records and there are child records left pointing at nothing.","data@windrose.co"),
 ("Can't log in after changing my email","I changed my email address and now sign-in says the account doesn't exist.","jules@redkite.io"),
 ("Our totals don't match Salesforce","Finance says our totals are 3% off from Salesforce. Same period, same currency.","finance@atlasbridge.com"),
 ("Webhook payload is missing our custom fields","We added a custom field last month and it isn't in the webhook body.","dev@clearpath.dev"),
 ("Duplicate push notifications on iPhone","Every notification arrives twice on my iPhone but once on my laptop.","marco@stonepine.co"),
 ("Billing address change keeps failing","We moved offices and the billing address form rejects our postcode.","finance@yewtree.co.uk"),
 ("Retention policy didn't delete anything","We set a 90-day retention rule two weeks ago and nothing has been deleted.","compliance@northfield.example"),
 ("Sign-in broke after our IdP metadata refresh","We refreshed SAML metadata yesterday and now nobody can sign in.","it@bellwether.io"),
 ("Export opens with garbled characters in Excel","Our finance export has weird characters where the currency symbol should be.","finance@harborline.co"),
 ("New team member can't see the shared folder","We shared a folder with a new hire and she sees nothing in it.","ops@silverleaf.co"),
 ("API pagination gives us duplicates","Paging through 80k records we get some records twice.","backend@tideline.dev"),
 ("Workspace is slow since a big import","We imported 200k records last week and everything is sluggish.","ops@cobaltridge.com"),
 ("500 error saving a record with an emoji","Any record with an emoji in the title fails to save with a 500.","support@paperkite.co"),
]

def gen_customers(n=200000):
    domains = ["northwind-labs.com","arborhealth.io","lumen-partners.com","brightpath.co","ridgeway.group","quarrysystems.com","hexaflow.dev","delftworks.nl","stonebridge.io","calderandco.com","meridian-bank.example","nimbusworks.com","fernhill.studio","oakandpine.co","tidewatercpa.com","vantagegrid.com","kestrelgroup.com","larkspurhq.com","mapleandmain.com","trailheadco.com"]
    plans = ["starter","growth","business","enterprise"]
    rows=[]
    for i in range(n):
        d = random.choice(domains)
        rows.append((f"user{i}@{d}", f"User {i}", random.choice(plans), round(random.uniform(29,2400),2), random.choice(["IN","US","EU","UK","AU"]), f"2024-{random.randint(1,12):02d}-{random.randint(1,28):02d}"))
    # real contacts from the ticket set, so lookups actually resolve
    names = ["Mira Kapoor","Dev Ops","Lumen IT","Brightpath Ops","Ridgeway Data","Quarry Eng","Hexaflow Platform","Delft Finance","Stonebridge Admin","Calder Ops"]
    for i,(_,_,email) in enumerate(TICKETS):
        rows.append((email, names[i % len(names)], random.choice(plans), round(random.uniform(29,2400),2), random.choice(["IN","US","EU","UK","AU"]), f"2024-{random.randint(1,12):02d}-{random.randint(1,28):02d}"))
    return rows

def build():
    os.makedirs("data", exist_ok=True)
    json.dump([{"id":k,"title":t,"tag":g,"body":b} for k,t,g,b in KB], open("data/kb.json","w"), indent=1)
    json.dump([{"id":f"T-{i+1001}","subject":s,"body":b,"customer_email":e} for i,(s,b,e) in enumerate(TICKETS)], open("data/tickets.json","w"), indent=1)
    if os.path.exists("data/support.sqlite"): os.remove("data/support.sqlite")
    con = sqlite3.connect("data/support.sqlite")
    con.execute("CREATE TABLE customers (email TEXT, name TEXT, plan TEXT, mrr REAL, region TEXT, joined TEXT)")
    con.executemany("INSERT INTO customers VALUES (?,?,?,?,?,?)", gen_customers())
    con.execute("CREATE INDEX idx_customers_email ON customers(email)")
    con.commit(); con.close()
    print("kb", len(KB), "tickets", len(TICKETS))

if __name__ == "__main__":
    build()

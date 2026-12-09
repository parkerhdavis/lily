# Legacy Mappings

Two source forms are common. The old EPQ is an AcroForm with stable field names and the converter maps it automatically. The handwritten Joint Trust Planning form has no fields and must be read page by page.

# Old EPQ (AcroForm)

The old EPQ is the form retired on 2026-11-30: a few hundred AcroForm fields with names such as `a.client.first_name`, `people.01.name`, `household.trust_name`, and `estate.real.1.description`.

`map-legacy` performs this table and writes the dropped values into the report:

| Old field | New field | Notes |
| --- | --- | --- |
| `a.client.*`, `b.client.*` | Same | All identity fields except `other_names` |
| `a.client.other_names`, `b.client.other_names` | Preferred name or About You Notes | The field is gone; preserve the value |
| `people.NN.name`, `.rel_a`, `.rel_b`, `.phone` | Same | NN 01-11, after removing the client rows |
| `people.NN.dob`, `.email`, `.address` | Dropped | Report the values |
| `household.trust_name` | Same | |
| `household.trustee.N.name` | Same | Name only |
| `household.no_minor_children` | Same check | |
| `household.guardian.N.name` | Same | Name only |
| `household.guardian.conditions` | Same | |
| `household.child.NN.contact`, `.name`, `.age` | Same | |
| `household.child.NN.outright`, `.in_trust` | Same checks | |
| `household.tangible.recipient` | Same | |
| `household.distribution.summary`, `.instructions` | Same | |
| `household.notes` | Same | |
| `household.existing.notes` | Dropped | Report the value |
| `a.fpoa.N.name`, `b.fpoa.N.name` | Same | `.contact` numbers dropped |
| `a.hpoa.N.name`, `b.hpoa.N.name` | Same | `.contact` numbers dropped |
| `a.pr.N.name`, `b.pr.N.name` | Same | `.contact` numbers dropped |
| `a.hipaa.N.name`, `b.hipaa.N.name` | `a.hipaa.names`, `b.hipaa.names` | Joined with newlines |
| `a.final.*`, `b.final.*` | Same | Checks and details |
| `a.notes`, `b.notes` | Same | |
| `estate.*` | Same | All worksheet rows |
| `sign.completed_by`, `sign.date` | `notes.freeform` | One completion sentence |
| `sign.check.*`, `sign.send.*` | Dropped | Closing page removed |
| `about.together` | Dropped | Jointness is inferred from Client B |
| Client rows in `people.NN` | Removed | Renumber the remaining contacts and set `about.relationship.married` when the rows say Spouse |

The old form listed both clients in the contact roster so each could be named as the other's spouse. The new form puts their relationship on About You, so the client rows are removed rather than copied. Renumber every later contact and every `household.child.NN.contact` reference. If the clients were the first two rows, old contact 3 becomes new contact 1.

The old form's contact dates of birth, emails, and addresses remain valid data if the client folder already has them in a `.lily`; they are simply absent from the new PDF.

# Handwritten Joint Trust Planning Form

A sample source was an 8-page scanned form titled “Joint Trust Planning – Client Questionnaire.” It is landscape, handwritten, and has no AcroForm fields. Read the pages with the `images` command and the `read` tool.

| Page | Content | New field |
| --- | --- | --- |
| 1 | Today's date, Client #1/#2 name, address, phone, email, DOB | `notes.freeform` for the date and any plan-type note; `a.client.*`/`b.client.*` for the identities |
| 1 | Children table: name, DOB, outright/trust column, age column | `people.NN.name` and `.rel_a/.rel_b`; `household.child.NN.contact/name`; `children.notes` for DOB, location, and family notes |
| 2 | HPOA agent and alternates, both clients | `a.hpoa.N.name`, `b.hpoa.N.name` |
| 3 | GPOA agent and alternates, both clients | `a.fpoa.N.name`, `b.fpoa.N.name` |
| 4 | Real property and accounts | `estate.real.N.*`, `estate.account.N.*` |
| 5 | Business entities | `estate.business.N.name/ownership`; entity structure in ownership or `estate.notes` |
| 6 | Guardians and successor trustees | `household.no_minor_children` for N/A guardians; `household.trustee.N.name`; co-trustee election in `household.notes` |
| 7 | Client #1 personal representative and beneficiaries | `a.pr.N.name`; distribution in `household.distribution.summary/instructions` |
| 8 | Client #2 personal representative and beneficiaries | `b.pr.N.name`; distribution in `household.distribution.summary/instructions` |

## Reading Choices

- **Client names.** Split the printed name into first, middle, last. A nickname in quotes is `other_names` and `preferred_name`. A handwritten name under the printed surname is a clue, not a fact; use it only when legible and flag it.
- **“S.A.”** in Client #2's address cell means same as above. Copy Client #1's address, city, state, ZIP, and county.
- **Children.** The handwritten entries in the “Out Right … or Held in Trust” column are often locations or family notes, not the election. Put them in `children.notes` and flag the missing outright/trust choice.
- **Agents and alternates.** The form names an agent and two alternates per client. A handwritten name below the second alternate is a third alternate; put it in the `.4` field for that role. The new form has three alternate slots.
- **Successor trustees.** The form asks whether each trustee acts as a co-trustee or individually. The new form only orders First, Second, Third; put the co-trustee election in Distributions Notes and flag it.
- **Trust name.** This form never asks for a trust name. If a plan-type note says “will based,” leave the trust name blank and flag the contradiction with the filled successor-trustee table.
- **Beneficiaries.** The form's 100% spouse row and “kids in equal shares” row map to a spouse-first, then children in equal shares distribution. The form's per-stirpes/per-capita boxes are a review item because the new form defaults to per stirpes.
- **Accounts.** “Needs POD” belongs in the beneficiary cell or `estate.notes`. A business account named “Example Holdings” may be the same account as the Chase row; flag the ambiguity rather than duplicating the value silently.
- **Business structure.** The new business table has no entity-structure column. Put “100% — S Corp” in ownership and repeat the structure in `estate.notes`.
- **Adviser and deed notes.** A handwritten adviser note or deed mechanic goes in `estate.notes`; it has no dedicated field.

## Values With No New Field

| Legacy value | Where it goes |
| --- | --- |
| Contact date of birth, email, mailing address | Conversion report; Contacts Notes if useful |
| Co-trustee election | Distributions Notes, plus a review item |
| Per-stirpes/per-capita election | Distributions Notes, plus a review item |
| Completed-by date | `notes.freeform` |
| Plan type (“will based”) | `notes.freeform` and Distributions Notes |
| Entity structure | Business ownership cell and `estate.notes` |
| Adviser, deed, POD mechanics | `estate.notes` |

# General Rules

- The source is evidence; cite the page number on every scanned value.
- Do not invent a value to fill a blank. A blank field plus a review item is the correct output.
- Do not copy a value into two fields unless the form genuinely asks for it twice; the report should be able to explain every entry.
- Use full names in roles, not roster numbers. The importer resolves names against the roster and the two clients.
- The two clients are not contacts. Never copy them into the roster; their relationship belongs on About You.
- The new form is 13 pages. A different page count means the builder or the answers file is wrong; stop and investigate.

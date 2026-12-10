# New Field Map

The current questionnaire is 13 pages and 201 fields: 184 text fields and 17 checkboxes. Section headings and explanatory prose are printed, not fields. Role fields are names only; the Lily importer resolves a name against the Contacts roster and the two clients.

# Covers

No fields. The main cover is followed by a full-page divider for Part One and another for Part Two. Each divider lists the sections in that part.

# About You

Two side-by-side identity panels. Client A is `a.client.*`; Client B is `b.client.*`.

| Field | Label | Notes |
| --- | --- | --- |
| `.first_name` | First name | Required |
| `.middle_name` | Middle | |
| `.last_name` | Last name | Required |
| `.preferred_name` | Preferred name | |
| `.dob` | Date of birth | |
| `.phone` | Phone | |
| `.email` | Email | |
| `.address` | Street address | |
| `.city` | City | |
| `.state` | State | |
| `.zip` | ZIP | |
| `.county` | County of residence | Drives the trust and will venue |

Below the two panels is one full-width choice row for the clients' relationship. It applies only when Client B is completed; a single client leaves it blank.

| Field | Label |
| --- | --- |
| `about.relationship.married` | Married |
| `about.relationship.civil_union` | Civil Union |
| `about.relationship.partners` | Partners |
| `about.relationship.other` | Other (Notes) |

`Married` is the ordinary joint case and the importer treats Client B as the spouse. The other choices are recorded, but they need attorney review because the templates' spouse language does not automatically fit them. `Other` is explained in the About You notes.

# Contacts

Eleven roster rows. The field prefix is `people.NN`, with `NN` from `01` to `11`. The two clients are not contacts; they are named on About You.

| Field | Label |
| --- | --- |
| `.name` | Full legal name |
| `.rel_a` | Relationship to Client A |
| `.rel_b` | Relationship to Client B |
| `.phone` | Phone |

The new form does not collect a contact's date of birth, email, or mailing address. Do not put those values into a placeholder field; they belong in the conversion report and, if useful, the Contacts Notes.

# Children

| Field | Label | Notes |
| --- | --- | --- |
| `household.no_minor_children` | We do not have minor children | Checkbox |
| `household.guardian.1.name` | Guardian | Name only |
| `household.guardian.2.name` | Alternate Guardian | Name only |
| `household.guardian.conditions` | Conditions or wishes for the guardian | Free text |
| `household.child.01..04.contact` | Child no. | Roster number |
| `household.child.01..04.name` | Name | |
| `household.child.01..04.outright` | Outright | Checkbox |
| `household.child.01..04.in_trust` | In trust | Checkbox |
| `household.child.01..04.age` | Age for full distribution | Free text; leave blank for outright |
| `children.notes` | Notes | |

# Your Estate

| Field | Label | Notes |
| --- | --- | --- |
| `estate.real.1..4.description` | Description or address | |
| `estate.real.1..4.title` | How title is held | |
| `estate.real.1..4.value` | Approx. value | |
| `estate.account.1..6.institution` | Institution and type | |
| `estate.account.1..6.value` | Approx. value | |
| `estate.account.1..6.beneficiary` | Named beneficiary | |
| `estate.insurance.1..2.policy` | Insurer and policy | |
| `estate.insurance.1..2.face` | Face amount | |
| `estate.insurance.1..2.beneficiary` | Beneficiary | |
| `estate.business.1..2.name` | Business name | |
| `estate.business.1..2.ownership` | Your ownership | Put the entity type here when it has no column |
| `estate.business.1..2.value` | Approx. value | |
| `estate.liability.1..4.creditor` | Creditor | |
| `estate.liability.1..4.balance` | Balance | |
| `estate.liability.1..4.notes` | Notes | |
| `estate.gift.1..2.description` | What, and from whom | |
| `estate.gift.1..2.value` | Approx. value | |
| `estate.notes` | Notes | Adviser notes, deed mechanics, anything else |

# Client A's Decisions and Client B's Decisions

Client A uses `a.*`; Client B uses `b.*`. Each page has the same fields.

| Field | Label | Notes |
| --- | --- | --- |
| `.fpoa.1.name` | Agent | Financial power of attorney |
| `.fpoa.2.name` | First Alternate | |
| `.fpoa.3.name` | Second Alternate | |
| `.fpoa.4.name` | Third Alternate | |
| `.hpoa.1.name` | Agent | Health care power of attorney |
| `.hpoa.2.name` | First Alternate | |
| `.hpoa.3.name` | Second Alternate | |
| `.hpoa.4.name` | Third Alternate | |
| `.pr.1.name` | First Choice | Personal representative |
| `.pr.2.name` | First Alternate | |
| `.pr.3.name` | Second Alternate | |
| `.pr.4.name` | Third Alternate | |
| `.hipaa.names` | Names | One name per line; free text |
| `.final.burial` | Burial | Checkbox |
| `.final.cremation` | Cremation | Checkbox |
| `.final.details` | Where, or any details | |
| `.notes` | Notes | |

# Distributions

| Field | Label | Notes |
| --- | --- | --- |
| `household.trust_name` | Full Name of the Trust | Blank for a will-based plan |
| `household.trustee.1.name` | First | Name only |
| `household.trustee.2.name` | Second | Name only |
| `household.trustee.3.name` | Third | Name only |
| `household.tangible.recipient` | Recipient or Description | Personal belongings |
| `household.distribution.summary` | Summary for Your Engagement Letter | One or two sentences |
| `household.distribution.instructions` | Instructions or Notes | Free text |
| `household.notes` | Notes | Trust/co-trustee and distribution caveats |

# Notes

| Field | Label |
| --- | --- |
| `about.notes` | Notes on the About You page |
| `people.notes` | Notes on the Contacts page |
| `children.notes` | Notes on the Children page |
| `notes.freeform` | The full-page Notes section |

# Checks

The new form has these checkboxes:

- `about.relationship.married`, `.civil_union`, `.partners`, `.other`
- `household.no_minor_children`
- `household.child.01.outright`, `household.child.01.in_trust`
- `household.child.02.outright`, `household.child.02.in_trust`
- `household.child.03.outright`, `household.child.03.in_trust`
- `household.child.04.outright`, `household.child.04.in_trust`
- `a.final.burial`, `a.final.cremation`
- `b.final.burial`, `b.final.cremation`

# Fields the New Form Does Not Have

These values are common in older forms but have no new field. Put the value in the nearest Notes field and add a review item; do not invent a field.

- A client's other names, maiden name, or former name. Put it in the preferred-name field when that is what the client uses, otherwise in About You Notes.
- A contact's date of birth, email, or mailing address.
- Role roster numbers (the new form is name-only).
- A co-trustee versus individual election for successor trustees.
- A per-stirpes or per-capita election (the new form defaults to per stirpes and asks for a different arrangement in Notes).
- A plan type (will-based versus trust-based) as a field; use Distributions Notes and the trust name.
- A completed-by or completed-date field; use the final Notes page.
- Existing documents and prior marriages; use the nearest Notes section.

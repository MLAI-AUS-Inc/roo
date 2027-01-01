# Set up an MLAI event with Roo

Active MLAI admins and committee members can use a private Slack DM with Roo
or a verified private MLAI Chat conversation with Roo selected. Keep the same
account and DM throughout. Roo creates new listings on the
[Australian AI Events Calendar](https://luma.com/australian-ai).

## Start with a short brief

> Please set up an event called AI Demo Night on 14 January 2030 from 6.15 to
> 7.45 pm Melbourne time. We have 80 places at Example Hall, 123 Example St,
> Melbourne. Local founders will demo their AI prototypes and get audience
> feedback. Allow 15 minutes for questions. Use the usual tickets.

Use the actual venue and address or a private HTTPS meeting link. Include the
capacity even for a free event. Add the speaker, agenda or ticket changes if
you know them. Roo asks for missing details together. Melbourne time is the
default. Specify the city for other Australian time zones.

1. **Check the preview.** This step leaves Luma untouched. For a correction,
   reply with something like “Event details, the capacity is 65 and admission
   is free.” A new preview replaces the old one. Check the date, venue, copy,
   prices, cutoff, questions and emails. Confirm the venue agreement and budget
   allow the proposed format and capacity.
2. **Create the draft.** Send the exact `create event …` line Roo gives you,
   on its own within 30 minutes. This creates a real unlisted Luma event with
   registration closed. Keep its link private. Review it on a phone and a
   computer. Check artwork, booking information, payment setup and host access.
   Add the intended host in Luma for registration notifications.
3. **Open registration.** When ready, send the separate `publish event …` line
   in the same DM within 24 hours. Roo checks the saved event, makes it public,
   opens registration and reads the result back. Only share the link after
   verification. This action sends no invitations or marketing campaigns.

## Defaults to check

| Setting | What Roo prepares |
| --- | --- |
| Paid entry | Standard A$24.60 first, Early Bird A$14.60 for up to 10 people, Late Bird A$34.60 for up to 50 people. Standard receives the remaining early allocation. |
| Cutoff | Early Bird and Standard close when Late Bird opens, 48 hours before the start. With less time left, the default is Standard only. Ask for a specific cutoff if needed. |
| Capacity | All tickets share one event limit. For 210 places, the three limits are 200 Standard, 10 Early Bird and 50 Late Bird. Late Bird can sell only the places still available. |
| Variations | Ask for a free event, one fixed price, or different prices and allocations. |
| Guest privacy | One ticket per person, approval for every tier, hidden guest list, exact location for approved guests, waitlist off. |
| Registration | Required under-18 and dietary questions, including “None” for diet. Optional, unchecked consent to future invitations and community news. |
| Emails | Pending approval, confirmation, reminders and Luma’s standard feedback email. |
| Volunteer points | Eligible paid events explain half-price or free tickets near the top when automatic Member perks are enabled. Roo never spends points during setup. |
| Artwork | A square MLAI cover and one matching 1600 × 400 animated GIF. Supply an original square Luma CDN cover to use its image and colours, or supply a matching GIF as well. |

For bespoke artwork like the [GPU event](https://luma.com/austra-96ek),
provide both original `images.lumacdn.com` links. Check that the GIF matches the
cover’s lighting, colours and lettering and reads well as a still frame. Keep
the originals with the event assets. See [Ryan’s event checklist](https://app.notion.com/p/3e09c67419c880dea3fdf3b2815b0acb)
for staffing, working with children checks, food, venue access, check-in and AV.
Assign those tasks separately. Roo cannot verify on-site arrangements.

## If something changes

- **Before creation**, start a correction with “Event details …”. Resend the
  full brief if the preview expired. Keep one unfinished brief per DM.
- **After creation**, use the existing management link for changes. If someone
  alters a checked field, Roo blocks publication. Resolve the issue in Luma.
- **If Roo times out**, inspect the Australian AI calendar and the original
  listing before retrying. Repeating a successful create command retrieves the
  same saved draft while the receipt lasts. A repeated publish command after an
  attempted update only checks the result. Never start another listing to fix
  an uncertain result.
- **If access fails**, check your current committee or admin role and the
  account linked to your private conversation. Never paste a Luma key in chat.

## Release and support

Release the backend endpoint before Public Roo. The backend needs the existing
Australian AI calendar credential, a shared cache and the isolated Roo service
key. Roo only needs its existing backend connection. No Notion login is needed.
The [runtime skill](../roo-standalone/skills/luma_events/SKILL.md) exposes
preview and the two existing attendance actions. Only the original authenticated
message can confirm a write. Changing the Notion page does not automatically
change these defaults. Update the backend playbook and its tests together.

For an authorised rollout, check a private preview first, then a real organiser's
closed draft. Check images, questions, checkout and notifications on that draft.
Only publish a listing the organiser wants live. The backend switch
`ROO_LUMA_EVENT_SETUP_ENABLED=false` suspends setup without affecting reports.

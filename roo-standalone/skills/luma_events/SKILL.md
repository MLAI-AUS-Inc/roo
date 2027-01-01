---
name: luma-events
description: Set up new MLAI events on the Australian AI Events Calendar or report Luma registrations and attendance.
routing:
  use_when: >
    Create a new event, workshop or meetup, even without naming Luma or giving all details.
    Use setup_event for “Event details …” edits to an unsaved preview too.
    Use report actions for counts, check-ins and exports.
  avoid_when: >
    Discovery, copywriting, existing listing edits or advice (respond_in_chat).
    Discounts or coworking (mlai-points).
  examples:
    - {text: "Please set up an event, here’s some details", action: setup_event}
    - {text: "Event details, make it 55 seats", action: setup_event}
    - {text: "how many people registered for the april 29 event", action: attendee_report}
    - {text: "who's coming to the patient-data workshop?", action: attendee_report}
    - {text: "export the attendee list as a csv", action: export_attendee_csv}
    - {text: "how many signed up for thursday's event?", action: attendee_report}
  negative_examples:
    - {text: "what's the topic for this week's meetup?", instead: respond_in_chat}
    - {text: "Draft a post promoting my event", instead: respond_in_chat}
    - {text: "How do I create a Luma event?", instead: respond_in_chat}
    - {text: "can you inspect the CSV I uploaded and tell me the columns?", instead: respond_in_chat}
    - {text: "how many people used the coworking space this week", instead: mlai-points}
actions:
  - name: setup_event
    description: >
      Preview only. Use explicit facts, local ISO date-times with IANA zone, AUD cents. Keep venue and links private.
    params:
      continue_draft: {type: boolean, description: "True only for explicit edits or answers to an unfinished event preview. Send only changes."}
      name: {type: string}
      start_at: {type: string}
      end_at: {type: string}
      timezone: {type: string}
      venue: {type: string}
      meeting_url: {type: string}
      capacity: {type: integer}
      summary: {type: string, description: "One or two public sentences from the organiser's topic, audience and takeaway. Plain text."}
      speaker: {type: string}
      agenda: {type: string}
      cover_url: {type: string, description: "Supplied original images.lumacdn.com cover URL only."}
      banner_url: {type: string}
      free: {type: boolean, description: "True only for a completely free event."}
      standard_cents: {type: integer, description: "Explicit AUD standard price in cents. For a single price set both bird counts to zero."}
      early_cents: {type: integer}
      late_cents: {type: integer}
      early_count: {type: integer, description: "Early bird allocation. Zero omits this tier."}
      standard_count: {type: integer}
      late_count: {type: integer}
      cutoff: {type: string}
  - name: attendee_report
    description: Report registration/check-in counts for recent or specific events.
    params:
      event_count: {type: integer, description: "How many recent events (default 3)."}
      event_date: {type: string, description: "Specific event date if given."}
  - name: export_attendee_csv
    description: Same report but explicitly uploading attendee CSV files.
    params:
      event_count: {type: integer}
      event_date: {type: string}
      include_csv: {type: boolean, description: "Set true."}
---

# MLAI events on Luma

Use the [event checklist](https://app.notion.com/p/3e09c67419c880dea3fdf3b2815b0acb)
and [GPU event](https://luma.com/austra-96ek) for context. The backend owns the
versioned playbook, live role checks, saved review and Australian AI credential.

## New events

1. Ask in a private Roo conversation. Only active MLAI admins and committee
   members can proceed. Extract facts from the current request. Ask for missing
   essentials together. Use “Event details …” to complete or revise a preview.
2. Show the backend preview verbatim. Check the venue agreement covers the
   proposed capacity and paid or free format. Review the local times, ticket
   limits and cutoff, attendee approval, guest privacy, age, diet and opt-in,
   confirmation, feedback and Roo Points language. Leave optional strategy
   questions out unless the organiser arranges them separately.
3. Only an exact, fresh create command from the same organiser can make the
   closed private event. Review its actual link, artwork, and host setup.
   Use an inline 4:1 GIF matching the cover's style. Keep all key details in text.
4. Only a separate publish command for that verified draft opens registration.
   Use the backend receipt to report success. On a mismatch or unknown outcome,
   check the existing listing before retrying. Never invite guests, send a
   campaign, change payment accounts, spend points or add a host as a side effect.

## Reports

Ask mlai-backend for approved guests on managed events only. Send the verified
requester Slack ID. Defaults are three recent ended events and approved guests.
Use YYYY-MM-DD for a specific date. Upload CSVs only for explicit export or
attendee list requests, never persist them. Report access confers no write rights.
Never request, store or reveal Luma keys in Roo.

---
name: company-context-lookup
description: Retrieve published MLAI knowledge and answer with verified quotes
routing:
  use_when: Company information needs retrieval beyond supplied Slack history. Resolve references into query.
  avoid_when: History already answers it (respond_in_chat), unrelated questions, or actions. No private memory or web search.
  examples:
    - {text: "What is our published invoice policy?", action: lookup}
    - {text: "Look up MLAI's startup investment strategy", action: lookup}
    - {text: "Find the company policy on project expenses", action: lookup}
  negative_examples:
    - {text: "Summarize Jimmy's message above", instead: respond_in_chat}
    - {text: "Create a Linear issue", instead: linear-channel-issues}
actions:
  - name: lookup
    description: Retrieve published sources and answer from verified passages.
    params:
      query:
        type: string
        description: >
          Self-contained question resolved from supplied context. Never invent missing details.
---

# Company Context lookup

Use the dedicated read-only Company Context API to retrieve published knowledge.
Conversation context helps interpret the question; it is not published knowledge.
Return only verified source passages and titles, abstaining without evidence.
Never fall back to general model knowledge or private administrative memory.

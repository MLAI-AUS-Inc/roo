---
name: content-factory
description: Show founders the way to MLAI Chat, where they write articles and look after their website
routing:
  use_when: >
    The user wants an article or blog post for a website (write one, find a topic
    or keywords, publish one), or something done to a founder's website: connect or
    reconnect GitHub, scan a repo or domain, set up a blog or articles section.
    Founders do this in MLAI Chat now, and this skill shows them the way.
  avoid_when: >
    Summarising, reviewing, or giving opinions on EXISTING content someone shared.
    Research that is not aimed at producing site content. Questions about code or
    git itself. "Connect me with someone" (connect-users). Vocabulary alone
    ("article", "blog") is not intent.
  examples:
    - {text: "write me an article about how to build an ai agent harness", action: articles}
    - {text: "what should I write about next for woofya.com.au?", action: articles}
    - {text: "recommend a topic for my next blog post", action: articles}
    - {text: "publish this article as a PR", action: articles}
    - {text: "scan the repo for the domain mlai.au", action: website}
    - {text: "set up a blog section on my site", action: website}
    - {text: "reconnect github for mlai.au", action: website}
    - {text: "I need to reauthorise github", action: website}
    - {text: "github access is broken for studynash.co, can you fix it?", action: website}
  negative_examples:
    - {text: "can you summarise this article for me?", instead: respond_in_chat}
    - {text: "what's the topic for this week's meetup?", instead: respond_in_chat}
    - {text: "research the best time to post on linkedin", instead: respond_in_chat}
    - {text: "connect me with someone who writes blog content", instead: connect-users}
actions:
  - name: articles
    description: Find a topic, write, change, or publish an article or blog post.
  - name: website
    description: Connect or reconnect GitHub, scan a repo or domain, or set up a website's articles section.
---

# Articles and websites

Both live in MLAI Chat. Roo answers with one link and does nothing else:

- `articles`: https://chat.mlai.au/my-startup/articles
- `website`: https://chat.mlai.au/my-startup/website

The words are in `roo/moved_to_chat.py`. They also close cards from before the move whose buttons
somebody still presses.

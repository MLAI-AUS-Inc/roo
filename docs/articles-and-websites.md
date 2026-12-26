# Articles and websites are in MLAI Chat

Since December 2026 founders write articles and look after their website in MLAI
Chat. Roo no longer scans repositories, connects GitHub, sets up an articles page,
quotes article prices, starts articles or publishes them.

What Roo still does:

- The skill `content-factory` answers a wish for an article, or for something done
  to a founder's website, with one link. Its name stays because explicit
  `ROO_ENABLED_SKILLS` lists name it. The words are in `roo/moved_to_chat.py`.
- A button on an older card closes that card: the buttons go, and a line says where
  the work is done now. It does the same when somebody presses it in MLAI Chat
  ([button presses from MLAI Chat](chat-topic-actions.md)). Nothing is started or paid.
- `/roo connect github` answers with the link to the website page.

`POST /api/callbacks/content-factory` is gone. Nobody calls it any more.

A release removes `github-integration` from an explicit `ROO_ENABLED_SKILLS` list and
takes `CONTENT_FACTORY_URL` and `CONTENT_FACTORY_API_KEY` out of the server's `.env`.
A release that fails puts the previous `.env` back.

Questions about curated article and run data still go through the skill `mlai-data-query`.

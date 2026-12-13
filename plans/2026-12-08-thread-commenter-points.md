# Award Roo Points to thread commenters

1. Recognize an explicit request such as “@Roo give everybody who commented in this thread two Roo points”. Bind the amount to the command and use the signed Slack workspace, requester, channel, parent and command timestamps.
2. Check the existing full Points Admin role. Read every page of replies up to the command. Collect each eligible human author once, skipping the root, the requester, bots and system events. Stop before awarding anyone if the thread cannot be read completely.
3. Resolve mirrored MLAI Chat replies to verified profile IDs, including members with no Slack identity. Combine replies across devices and Slack aliases.
4. Use the existing manual award endpoint and weekly allowance. Bind each recipient's operation to the command message so redelivery cannot add another credit. Confirm each ledger result, DM newly credited people, and report partial or uncertain outcomes in the thread.
5. Exercise the mention route, pagination, permissions, recipient filtering, replay and failure reporting against synthetic Slack and backend responses.

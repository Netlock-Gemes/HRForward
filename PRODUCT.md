# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users
One person: the owner. Private tool, not public. Used equally on phone and laptop, often at night, to set up and check Telegram forwarding routes.

## Product Purpose
HRForward watches Telegram channels with the owner's user account and copies every new video/document from source channels to destination channels (no "Forwarded from" header). The web dashboard is where routes are created, edited, switched on/off and checked. Success: setting up a new route takes seconds, without looking up numeric chat IDs, and it is obvious at a glance that forwarding is working.

## Operating Context
- Runs as one Docker container on the `hrwells` server, behind forwarder.hrwells.dev, single admin login.
- Data in MongoDB (`routes` collection).
- The logged-in Telegram account already belongs to every channel it forwards from/to, so its dialog list is the natural source for picking channels.

## Capabilities and Constraints
- Route = name, sources[], destinations[], delay seconds, caption mode (original / filename / none) with filename options (clean filename, remove texts, keep extension), enabled flag.
- Only video and document messages are forwarded.
- A source→destination pair must be unique across routes.
- Chat IDs are numeric (`-100…`) or @usernames.

## Product Principles
- Names over numbers: show channel names and photos, keep IDs secondary.
- Status at a glance: is it on, is it moving, did anything fail.
- Few clicks: toggle, duplicate and edit in place without page reloads.

# Creator-owned published collections and stable card references

A collection is an ordered set of references to stable vocabulary cards in one explicit language pair, while learning state remains personal to the learner, card and practice direction. A creator may publish a collection without an editorial queue, but must confirm each of their own private cards for that collection. Restricted legacy cards cannot be exposed, and a reference to another creator's accessible card cannot grant or extend access.

This supersedes ADR 0002's private-only collections **only for explicitly confirmed collection publication grants**. Private cards retain their owner and private stored visibility. Another learner may read one only while a confirmed reference exists in a published collection owned by that card's creator. Unpublishing/deleting the collection or removing its reference removes that grant; other valid creator-owned grants can retain access. Independently published library cards and existing editor/admin restrictions are unchanged. Removing access never removes references, reviews or learner/card/direction progress, so republishing restores that same learning state.

Italian–Greek cards use the original Italian and Greek text slots regardless of the collection pair's canonical order. The generic API and both practice renderers map text using explicit language IDs. Migration normalizes reversed draft card text slots in place while preserving IDs, language-named grammar, review snapshots and progress keys; old snapshots remain interpretable through their own language IDs. Other pairs continue to use generic source/target aliases without introducing more language-specific columns.


## Personal notebook and Collection lifecycle

Ownership controls who can manage a card. Publication and confirmed grants control
who can read it. A personal notebook is the learner's own learning scope within
that access. It is independent of review history and identity.

Account-scoped card and Collection exclusions preserve the previous default
notebook for existing learners. A Collection reference in an active owned or
saved Collection takes precedence over a card exclusion. Personal removals for
one account are serialized before checking its remaining memberships. Removing an owned
published Collection from the notebook leaves the Collection, its saves, and its
grants accessible to others. The creator can manage it separately and add it
back. Removing a saved Collection changes only the saver’s notebook. Deleting
an owned Collection removes its exclusive cards from the creator's notebook,
clears the creator's obsolete source pointers, and removes the Collection's
grants. Unpublishing also ends grants through that Collection.

Active Vocabulary, Home, exports, and Practice use the same notebook predicate
on distinct accessible unarchived cards. Management and historical summaries
retain their existing authorization rules. Saving or restoring a Collection,
restoring an individual card, or adding a card to an active Collection
restores personal membership. Historical reviews and progress keep their IDs.

Global archival is a separate Vocabulary operation. Direct publication, a live
publication grant or another learner's Collection reference blocks archival. A Collection action
never globally archives cards. A text import can create a new card when its
destination has no matching card. An explicit reference can return a personally
removed card to the notebook while retaining its identity and learning history.

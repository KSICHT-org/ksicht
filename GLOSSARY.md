# KSICHT

KSICHT is a chemistry correspondence competition where participants solve task series across grades, attend events, and earn stickers.

## Language

### Stickers

**Sticker Assignment**:
A record granting a specific sticker to a participant, originating from a series, a task submission, or an event.
_Avoid_: Award, grant, badge

**Assignment Limit**:
A per-sticker rule (`unlimited`, `once_per_grade`, or `once_in_lifetime`) governing whether a participant may receive the sticker more than once. When awarding, any other series blocks a duplicate **Sticker Assignment**; when displaying, only a strictly earlier series or event grays out a later occurrence so the first occurrence stays solid.
_Avoid_: Cap, quota, cooldown

**Event Series Window**:
The half-open date interval from the previous series' submission deadline (or the grade's start date for the first series) up to, but not including, the current series' submission deadline, used to associate events and their **Sticker Assignments** with a series.
_Avoid_: Event period, series range

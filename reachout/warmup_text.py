"""Plain-text warm-up emails for a new mailbox.

Generates short, ordinary, friendly work emails in English, of the kind that
colleagues send each other. Each email has a subject, a greeting, one to three
short paragraphs, a sign-off and the sender's first name. There are no links,
addresses, prices, exclamation marks or sales wording.

All randomness comes from the caller's ``random.Random`` instance, so the same
seed always gives the same emails.

Run this file directly to self-check 200 generated emails.
"""

from __future__ import annotations

import random

SUBJECTS: tuple[str, ...] = (
    "Quick question about {day}",
    "Notes from today",
    "Catching up this week",
    "Plan for next week",
    "Following up from yesterday",
    "Lunch on {day}",
    "Meeting notes",
    "Thanks for today",
    "Checking in",
    "Update on the visit",
    "Your draft from yesterday",
    "Schedule for {day}",
    "Quick update",
    "Photos from Saturday",
    "Reminder about the review",
    "Our call on {day}",
    "Ideas for next month",
    "Feedback on the layout",
    "Team lunch plans",
    "Notes on the call",
    "Sorry for the delay",
    "Question about the schedule",
    "Round up for {day}",
    "Good news from today",
    "Following up on the list",
    "A few things before {day}",
    "Agenda for {day}",
    "Morning update",
    "Checking the numbers",
    "Files for the review",
    "Afternoon catch up",
    "Our chat today",
    "Quick note",
    "Thoughts on the plan",
    "Confirming {time} on {day}",
    "Weekend plans",
    "Next steps for the project",
    "Thanks for the help",
    "Training outline",
    "Feedback from last week",
)

BODIES: tuple[str, ...] = (
    "Just wanted to check whether you had a chance to look at {topic}. "
    "No rush at all, but it would help to know before {day}. "
    "I can walk you through the main points whenever suits you.",

    "Thanks again for your help with the setup this week. "
    "It made a real difference to how the day went.\n\n"
    "Let us pick up {topic} properly on {day} so we are both on the same page.",

    "I finished going through {topic} this morning. Most of it looks good to me. "
    "There are just two or three small points I would like to talk through, "
    "so could we find ten minutes on {day} at {time}?",

    "Quick note to say the team lunch is moving to {day}. "
    "Same place as before, and we will meet around {time}. "
    "Let me know if that works for you or if you need a different slot.",

    "I will write up the notes from today's discussion tonight and share them "
    "with you in the morning. Most of the action items are about {topic}, "
    "so please keep an eye out for those. Let me know if I missed anything.",

    "Sorry for the slow reply on this. The week got busy and I did not get back "
    "to {topic} until today. I have gone through it now and things look in order. "
    "Can we sync briefly on {day}?",

    "I hope your week has started well. I wanted to share a quick update on where "
    "things stand with {topic}. We are a bit ahead of the plan, and the rest of "
    "the work should be done by {day}. I will keep you posted.",

    "Did you get a chance to see the photos from Saturday? They turned out better "
    "than I expected. I have picked out a few favourites and will send them over "
    "once I sort the folder. Hope you had a good weekend too.",

    "Would you be around for a short call at {time} on {day}? I want to go over "
    "{topic} before we speak with the others. It should not take longer than "
    "twenty minutes, and it will save us some back and forth later.",

    "The schedule for next week is almost ready. I have moved a couple of visits "
    "around so that nobody is double booked. Please check your slots when you have "
    "a moment and tell me if anything clashes with your plans.",

    "Happy to help with {topic}. I think the best approach is to split the work "
    "into two parts and review each one on its own. I can take the first part and "
    "you could look at the second. Shall we try that and see how it goes?",

    "Good news from my side today. The team finished the review of {topic} earlier "
    "than we expected, so we have a bit more room for next week. I will share the "
    "updated timeline once my manager has looked at it.",

    "I have been thinking about the plan for next week. I would like to keep the "
    "mornings for focused work and use the afternoons for calls. If that works for "
    "you, I will update the calendar and send the invite over before {day}.",

    "Can you let me know which days suit you for the check in? I am flexible, "
    "although {day} works best on my side. Once I hear back I will book a room and "
    "send the details round to everyone involved.",

    "Thanks for sending over the details yesterday. I went through them again this "
    "morning and they look complete. I am going to start on the next step after "
    "lunch. I will let you know if I need anything else.",

    "Just a small reminder that the review meeting is on {day} at {time}. Please "
    "bring your notes on {topic} if you have them. We will spend most of the time "
    "on the open questions, so it would help to have those ready.",

    "Hope the trip went smoothly. Everything here is running as normal. The only "
    "thing left open is {topic}, and I think we can close it out next week. Let me "
    "know when you are back at your desk.",

    "I looked at the layout you shared and I think it reads clearly now. The "
    "headings are easier to scan, and the spacing feels right. I only suggest one "
    "change, which is moving the summary to the top. Otherwise it is in good shape.",

    "Are you still planning to join the team lunch? We are thinking of going on "
    "{day} around {time}. It would be good to catch up properly, since we have not "
    "had much time together lately. Let me know either way so I can plan.",

    "I wanted to say sorry for the delay in getting back to you on {topic}. There "
    "was a mix up with the files, and I have now sorted it out. You should have "
    "everything you need, so please let me know if anything looks off.",

    "Quick question about the timing on {topic}. Do you think we can finish before "
    "{day}, or should we plan for the following week? I want to tell the team "
    "something concrete by the end of today, so a rough answer is fine.",

    "Here is a rough round up of what we covered this week. We agreed on the main "
    "approach, we closed two of the open points, and the rest moves to next week. "
    "I will confirm the exact dates once everyone has replied.",

    "Morning. I hope you slept well. Today I am focusing on {topic} and expect to "
    "be in meetings for most of the afternoon. If you need anything before {time}, "
    "send me a message and I will reply as soon as I can.",

    "Thanks for the quick turnaround on {topic}. It helped us keep to the schedule, "
    "and the feedback from the others has been positive. Let us keep the same "
    "rhythm for next week if that suits you, and we can adjust as needed.",

    "I have checked the numbers for last month and they match what we expected. "
    "There was one small difference in the totals, which I have already corrected. "
    "I will send a clean copy over on {day} so that everyone works from the same version.",

    "The files for the review are now in the shared folder. I have put the latest "
    "version of each document in one place, so it is easier to find things. Take a "
    "look when you get a chance and tell me if anything is missing.",

    "Could we have a quick catch up on the {day} afternoon? I would like to hear how "
    "things are going on your side and where you might need support. Nothing formal, "
    "just a chance to talk through the week before it gets busy.",

    "Do you have a few minutes to look at {topic} before the meeting? I have a couple "
    "of questions about the second section and I would rather sort them out early. "
    "Anything you can share before {time} would be a big help.",

    "Our chat today gave me a lot to think about. I especially liked the idea of "
    "starting with a smaller pilot. I will draft a short plan over the weekend and "
    "share it on {day}. Please add anything you think I have missed.",

    "Weekend plans sound lovely. Hope the weather holds up for you. I am heading out "
    "on Saturday morning and should be back by the afternoon. We can pick up {topic} "
    "when we meet next, if that works for you.",

    "I have added a short section on next steps at the bottom of the document. It "
    "lists who is doing what and by when. Please check your name and let me know if "
    "the dates work. If anything needs changing, I can update it quickly.",

    "I hope you are doing well. I wanted to ask whether you have any thoughts on "
    "{topic}. Your view would really help us decide what to do next. Take your time, "
    "and we can talk through it properly on {day}.",

    "Just a heads up that the office will be quiet on {day} because of a holiday. "
    "Most of the team is off, so I will keep the calls to a minimum. If anything comes "
    "up, send me a note and I will pick it up when I am back.",

    "Thanks for thinking of me for the training session. I would be happy to take "
    "part, and the topic suits my week well. Could you send me the outline when it is "
    "ready? I will look at it before {day}.",

    "Last week we talked about a few ideas for the next project. I have written them "
    "down and grouped them by how much effort they need. The quick wins are at the top. "
    "Let me know which ones you would like to test first.",

    "I think we are close to finishing {topic}. Only the final review and a short note "
    "to the client remain. I can handle the note myself if you are busy. Let me know "
    "by {day} so I can plan the rest of the week.",

    "Just confirming that we are set for {time} on {day}. I have booked the small "
    "meeting room and sent the agenda to everyone. If anything changes on your side, "
    "please let me know so I can update the invite.",

    "I have been going through the feedback from last week and there are some useful "
    "points in it. Most people liked the simpler format, but a few asked for more detail "
    "on the timelines. I think we can handle that without much extra work.",

    "Next steps for the project are fairly clear now. We need to finish {topic}, get "
    "sign off from the team lead, and then share the update with the wider group. I have "
    "put rough dates against each step, which you can change if needed.",

    "Thanks for the help with the paperwork this week. It was much faster than I "
    "expected, and it saved me a lot of time. I owe you a coffee, so let us plan "
    "something for {day} if you are around.",
)

REPLIES: tuple[str, ...] = (
    "Sounds good, I will look at it this afternoon and get back to you.",
    "Thanks for the update. {day} works for me, so let us keep that slot.",
    "Got it, thanks. I will go through the notes tonight and reply tomorrow morning.",
    "That makes sense to me. Let us go with the second option and see how it goes.",
    "Thanks for flagging this. I had missed that point, so I am glad you mentioned it.",
    "Sure, I can take a look at it on {day}. Will send my comments after that.",
    "Perfect, thank you. I will update my calendar now so I do not double book.",
    "Good to hear from you. Let us talk properly when we meet at {time}.",
    "Thanks, that helps a lot. I will share my version of the plan later today.",
    "No problem at all. I was out for most of the week, so this is all clear now.",
    "Appreciate you sending this over. I will have a proper look before the meeting.",
    "Works for me. I will bring my notes on the open points so we can close them.",
    "Thanks for the reminder. I had it in my diary but will double check the time.",
    "Looks good from my side. Only one small question, which I will send separately.",
    "Thank you for being so quick. This saves us a lot of back and forth.",
    "Yes, let us do that. I will send a short note once I have spoken with the team.",
    "Great, that is helpful. I will start on the next step first thing tomorrow.",
    "Thanks for your patience on this. I should have a proper answer for you by {day}.",
    "Agreed. I think the plan works well, and I am happy to take the first part.",
    "Lovely, thanks for the kind words. Let us catch up soon and talk through the rest.",
)

GREETINGS: tuple[str, ...] = ("Hi {to},", "Hello {to},", "Hey {to},")
SIGNOFFS: tuple[str, ...] = ("Thanks,", "Regards,", "Cheers,")
DAYS: tuple[str, ...] = (
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday",
)
TIMES: tuple[str, ...] = (
    "10 am", "11 am", "12 pm", "2 pm", "3 pm", "4 pm", "5 pm",
)
TOPICS: tuple[str, ...] = (
    "the meeting notes",
    "the invoice draft",
    "the photos from Saturday",
    "the plan for next week",
    "the client list",
    "the slides for the review",
    "the stock count",
    "the visit schedule",
    "the training outline",
    "the draft report",
)


def _first_name(name: str) -> str:
    """Return the first word of a name, or an empty string."""
    parts = name.split()
    return parts[0] if parts else ""


def _values(rng: random.Random, to_name: str) -> dict[str, str]:
    """Pick one value for each fill-in so every occurrence in an email matches."""
    return {
        "to": _first_name(to_name) or "there",
        "day": rng.choice(DAYS),
        "time": rng.choice(TIMES),
        "topic": rng.choice(TOPICS),
    }


def _fill(text: str, values: dict[str, str]) -> str:
    """Replace the {to}, {day}, {time} and {topic} fill-ins in text."""
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


def _body(
    rng: random.Random,
    values: dict[str, str],
    from_name: str,
    paragraphs: str,
) -> str:
    """Assemble greeting, paragraphs and sign-off into one plain-text body."""
    greeting = _fill(rng.choice(GREETINGS), values)
    sign = rng.choice(SIGNOFFS)
    me = _first_name(from_name)
    signoff = f"{sign}\n{me}" if me else sign
    return f"{greeting}\n\n{_fill(paragraphs, values)}\n\n{signoff}"


def compose(rng: random.Random, from_name: str, to_name: str) -> tuple[str, str]:
    """(subject, body) of one warm-up email."""
    values = _values(rng, to_name)
    subject = _fill(rng.choice(SUBJECTS), values)
    body = _body(rng, values, from_name, rng.choice(BODIES))
    return subject, body


def reply_text(rng: random.Random, from_name: str, to_name: str) -> str:
    """Body of a short reply to a warm-up email (no subject; the caller adds 'Re: ...')."""
    values = _values(rng, to_name)
    return _body(rng, values, from_name, rng.choice(REPLIES))


if __name__ == "__main__":
    PEOPLE: tuple[tuple[str, str], ...] = (
        ("Ananya Sharma", "Rahul Mehta"),
        ("Vikram Singh", "Neha"),
        ("", "Arjun Patel"),
        ("Meera Iyer", ""),
        ("", ""),
        ("Karan Malhotra", "Sunita Rao"),
    )
    BANNED: tuple[str, ...] = ("http", "www", "@", "!", "free")

    check_rng = random.Random(20261120)
    for i in range(200):
        from_name, to_name = PEOPLE[i % len(PEOPLE)]
        subject, body = compose(check_rng, from_name, to_name)
        text = f"{subject}\n{body}".lower()
        for word in BANNED:
            assert word not in text, f"banned {word!r} in email {i}: {subject!r}"
        assert "{" not in text and "}" not in text, f"unfilled placeholder in email {i}"
        assert len(body.split()) >= 20, f"body too short in email {i}: {body!r}"

        reply = reply_text(check_rng, from_name, to_name).lower()
        for word in BANNED:
            assert word not in reply, f"banned {word!r} in reply {i}"
        assert "{" not in reply and "}" not in reply, f"unfilled placeholder in reply {i}"

    print("warmup_text self-check passed: 200 emails and 200 replies")

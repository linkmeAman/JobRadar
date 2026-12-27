"""Tests for reading application mails; every company and person is invented."""

from __future__ import annotations

import unittest

from job_radar.sources.application_mail import body_text, classify, names, stage

THANKS = "Thank you for applying to Acme"


class ClassifyTests(unittest.TestCase):
    def test_kinds(self) -> None:
        cases = {
            "confirmation": [
                (THANKS, "We received your application and will review it soon."),
                (THANKS, "If you are not selected for this position, keep an eye on our"
                         " jobs page. If your profile fits, we will schedule an interview."),
                (THANKS, "If you do not hear from us in two weeks, your application has"
                         " not been successful."),
                ("Dana, your application was sent to Acme", "Backend Engineer"),
                ("Indeed Application: Backend Engineer", "Application submitted"),
                (THANKS, "Our recruiters will contact you to schedule an interview."),
            ],
            "rejection": [
                (THANKS, "Unfortunately, we will not be moving forward with your"
                         " application."),
                (THANKS, "We have decided to move forward with other candidates."),
                (THANKS, "We won’t be progressing your application, but if a new role"
                         " opens we will write."),
                ("Update from Acme", "We regret to inform you that you were not chosen."),
                ("Your application to Backend Engineer at Acme",
                 "The position has been filled."),
                (THANKS, "You were not selected for this role."),
                (THANKS, "After review we are unable to move your application forward."),
            ],
            "interview": [
                (THANKS, "We would like to invite you to a short call."),
                ("Interview invitation", "Hello Dana"),
                ("Next steps", "Please schedule a technical interview here."),
                ("Next steps with Acme", "Please complete the coding assessment."),
            ],
            None: [
                ("5 new jobs for Backend Engineer", "Acme is hiring in Pune."),
                ("Complete your application", "You started at Acme."),
                ("Update", "We'd love to chat. Sadly you were not selected."),
                ("Your application was viewed by Acme", "Good news."),
            ],
        }
        for expected, mails in cases.items():
            for subject, text in mails:
                with self.subTest(subject=subject, text=text):
                    self.assertEqual(classify(subject, text), (expected, False))

    def test_mixed_wording_is_unsure(self) -> None:
        for text in (
            "Unfortunately we cannot answer every applicant.",
            "Please complete your application by uploading a resume.",
            "When we met, we decided not to move forward.",
        ):
            self.assertEqual(classify(THANKS, text), ("confirmation", True))

    def test_stage(self) -> None:
        self.assertEqual(stage("Coding challenge", ""), "assessment")
        self.assertEqual(stage("", "A technical interview"), "technical_interview")
        self.assertEqual(stage("Next step", "A short call"), "recruiter_screen")


class NamesTests(unittest.TestCase):
    def test_company_and_title(self) -> None:
        both = ("Acme", "Backend Engineer")
        for subject, text, expected in (
            (THANKS, "Thanks for applying for the Backend Engineer position.", both),
            ("Your application to Backend Engineer at Acme", "", both),
            ("Thanks!", "Thank you for your interest in Acme and for applying to the"
                        " Backend Engineer role at Acme.", both),
            ("Indeed Application: Backend Engineer",
             "The following items were sent to Acme. Good luck!", both),
            ("Application received", "Thank you for applying for the position of Backend"
                                     " Engineer at Acme, we will be in touch.", both),
            (THANKS, "Your application for Backend Engineer has been received.", both),
            ("Dana, your application was sent to Acme", "", ("Acme", None)),
            (THANKS + "!", "Hi Dana, thank you.", ("Acme", None)),
            ("Thank you for applying to Procter and Example", "",
             ("Procter and Example", None)),
            ("Thanks for applying to Acme", "Your role at Acme Inc.", ("Acme", None)),
            # Not clear: two companies, two titles, or a title where a company goes.
            (THANKS, "Your application to Globex was received.", (None, None)),
            (THANKS, "For the Backend Engineer role and for the Data Engineer role.",
             ("Acme", None)),
            ("Thank you for applying to Senior Backend Engineer", "", (None, None)),
            ("Thank you for applying to our team", "", (None, None)),
            ("Thank you for your application", "", (None, None)),
        ):
            with self.subTest(subject=subject, text=text):
                self.assertEqual(names(subject, text), expected)


class BodyTextTests(unittest.TestCase):
    def test_inline_tags_join_and_blocks_split(self) -> None:
        html = (
            "<style>x{}</style><!--[if mso]>hidden<![endif]--><h1>Thank you for applying to Acme</h1><p>Hi Dana,\n you"
            " applied for the <b>Backend\nEngineer</b> role.</p>"
            "<h2>Similar jobs</h2><p>Data Engineer at Globex</p>"
        )
        self.assertEqual(
            body_text(html, None),
            "Thank you for applying to Acme\n"
            "Hi Dana, you applied for the Backend Engineer role.",
        )

    def test_plain_text_is_unwrapped_and_quotes_are_dropped(self) -> None:
        plain = (
            "We are not moving\nforward.\n\nOn Mon, Dana Iyer wrote:\n\n> Thank you"
        )
        self.assertEqual(body_text(None, plain), "We are not moving forward.")


if __name__ == "__main__":
    unittest.main()

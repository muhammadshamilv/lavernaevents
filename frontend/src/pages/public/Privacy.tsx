import { ShieldCheck } from "lucide-react";
import LegalPage, { type LegalSection } from "@/components/public/LegalPage";
import { siteConfig } from "@/lib/siteConfig";

const { name, contact, legal } = siteConfig;

// TEMPORARY: used only while the Service is tested on these hosts. Delete this
// list (and the line using it below) when the move to Hostinger + Cloudflare R2
// is done.
const TEMPORARY_HOSTS = [
  "For now, while the Service is being tested: Supabase (database and file storage), Render (servers) and Cloudflare Pages (website hosting).",
];

// LAWYER: review this whole page, especially the face-data clauses and the
// children's photos clause (DPDP Act s.9).
const SECTIONS: LegalSection[] = [
  // Hidden until VITE_LEGAL_NAME is set.
  ...(legal.entityName
    ? [
        {
          title: "Who we are",
          paragraphs: [
            `${name} is operated by ${legal.entityName}${legal.address ? `, ${legal.address}` : ""}.`,
          ],
        },
      ]
    : []),
  {
    title: "What this policy covers",
    paragraphs: [
      `This policy explains what personal information ${name} collects, why, who it is shared with, and the choices you have. It covers organizers and photographers who sign up, guests who receive an invitation, and anyone who uses an event's photo link.`,
    ],
  },
  {
    title: "Information we collect",
    items: [
      "Account details: your name, mobile number and email address, an optional profile photo, and your password (kept only in a hashed form we cannot read back).",
      "Event details you enter: event names, dates and places, and the names, mobile numbers and email addresses of the guests you add.",
      "Guest replies: the RSVP answers guests submit.",
      "Photos and videos uploaded to an event gallery.",
      "Records of the invitations and reminders sent from your account, so you can see their status.",
      "A review, if you choose to write one: the name you enter, an optional title, a star rating and your text.",
      "Payment records: the plan or pack bought, the amount, the order and payment reference and its status. We do not receive or store your card number, UPI PIN or bank account details.",
      "Basic technical data such as your IP address and browser type, used for security and to limit abuse.",
    ],
  },
  {
    title: "Photos, faces and selfies",
    paragraphs: [
      "When an event uses photo sharing, we scan the photos in its gallery for faces and keep a set of numbers describing each face (\"face data\") in our database. Face data is used only so people at that event can find the photos they appear in.",
      `Face data is deleted ${legal.faceDataRetentionDays} days after the event date, and photo search for that event then closes. This time limit applies to face data only. It does not delete the photos or videos: they stay in the event gallery until the organizer deletes them or asks us to. Face data is also removed whenever its photo is deleted.`,
      "When a guest takes a selfie to search, the selfie is processed in memory to find matching photos and is not stored: it is not saved to our storage or database. We keep only a simple count of how many searches and matches an event had. It is not linked to a name, an RSVP or an account.",
      "Before a guest searches, the page tells them how the selfie is used and asks them to agree.",
    ],
    callout:
      "Organizers choose which photos to upload and who receives the event's QR code or link, and can switch the QR code off at any time. Photo search is available only to people who have that link.",
  },
  {
    title: "How we use it",
    items: [
      "To run the Service: create your account, send invitations, collect RSVPs and show galleries.",
      "To verify your mobile number and keep your account secure.",
      "To take payments and activate your plan or topup.",
      "To send you service messages such as one-time codes and payment confirmations.",
      "To show a review on this website, only after we have read and approved it.",
      "To prevent fraud and misuse, and to fix problems.",
    ],
  },
  {
    title: "Guest details you add",
    paragraphs: [
      "If you add guests, you decide who to invite and you are responsible for having a good reason to contact them. We handle their details only to provide the Service to you, such as sending the invitation and recording their reply. We do not use guest details for our own marketing.",
      "Every invitation page has a button for guests who do not want to be contacted again. After a guest uses it, the Service sends that guest no further invitations or reminders, and the organizer can see that the guest opted out. WhatsApp messages are sent by the organizer from their own phone, so a guest who opts out should also tell the organizer.",
    ],
  },
  {
    title: "Who we share it with",
    paragraphs: [
      "We do not sell your personal information. We share it only with the service providers that help us run the Service, and only what each needs for its job:",
    ],
    items: [
      "Razorpay, to process payments.",
      "Fast2SMS, to send SMS messages and one-time codes.",
      "Brevo, to send email.",
      "Sentry, to record technical errors so we can fix them. These reports are scrubbed before they are sent: they do not include your name, phone number, email, password, cookies, or what you typed.",
      "Cloudflare R2 and Cloudflare's network, to store and deliver photos and other files.",
      "Hostinger, for the servers and database that run the Service.",
      ...TEMPORARY_HOSTS,
      "Authorities, when the law requires it.",
    ],
    callout:
      "WhatsApp invitations are not sent by us. The app opens WhatsApp on your own device with the message ready, and you send it from your own account. WhatsApp's own terms and privacy policy apply to that message. Some of our providers may store or process data on servers outside India.",
  },
  {
    title: "Cookies",
    paragraphs: [
      "We use essential cookies to keep you signed in and your account secure. We do not use advertising cookies.",
    ],
  },
  {
    title: "How long we keep it",
    paragraphs: [
      `We keep your account details while your account is open. Events, guest lists, photos and videos stay until you delete them or ask us to, and we do not delete them automatically, so please remove anything you no longer need. The one exception is face data, which is deleted ${legal.faceDataRetentionDays} days after the event date (see "Photos, faces and selfies" above).`,
      // LAWYER: confirm the account-deletion and payment-record wording below
      // (what is erased, what is kept, no refund on deletion, retention period).
      "You can delete your account yourself, at any time, in Account settings. This erases your name, email, mobile number and profile photo, and everything you created: events, guest lists, invitations, photos and videos, templates and notifications. It cannot be undone. If you have a paid plan, it ends when the account is deleted and we do not refund it; the screen tells you this before you confirm.",
      "Payment and invoice records (the amount, date, plan and order reference) are kept for as long as the law and our accounting require. After you delete your account they are no longer linked to your name or contact details.",
      // LAWYER: confirm that keeping reviews after account deletion is acceptable
      // (they are not linked to an account) and that the wording is right.
      "A review you wrote on our website is kept even after you delete your account, because it is not linked to your account, only to the display name you typed. If you want a review removed, email us and we will remove it.",
    ],
  },
  {
    title: "Keeping your information safe",
    paragraphs: [
      "We use encrypted connections (HTTPS), hashed passwords and access controls, and we limit how often sign-in and code requests can be made. No system is completely secure, so please keep your password private and tell us straight away if you think your account was misused.",
    ],
  },
  {
    title: "Your choices",
    paragraphs: [
      `You can view and update your name and photo in Account settings, delete photos from a gallery yourself, and delete your whole account there. To ask us to correct or delete other information, including a guest's details, your account or a review you wrote, email ${contact.email}. Where India's Digital Personal Data Protection Act, 2023 or other law gives you rights over your data, we will honour them. Guests who do not want to receive invitations can use the button on their invitation page, or tell the organizer or us.`,
    ],
  },
  {
    title: "Children",
    paragraphs: [
      "The Service is meant for adults who organize events. We do not knowingly collect personal information from children for their own accounts.",
      "Event photos can show children. Organizers who upload photos of children are responsible for having the consent of a parent or lawful guardian, and we remove such photos when a parent or guardian asks.",
    ],
  },
  {
    title: "Changes to this policy",
    paragraphs: [
      "We may update this policy from time to time. The date at the top shows when it last changed.",
    ],
  },
  {
    title: "Contact",
    paragraphs: [
      `For any privacy question or request, email ${contact.email}${contact.phone ? `, call ${contact.phone}` : ""}, or write to ${legal.address ?? contact.location}.`,
    ],
  },
  // Hidden until VITE_GRIEVANCE_NAME and VITE_GRIEVANCE_EMAIL are set.
  // LAWYER: confirm the 30-day response time.
  ...(legal.grievanceName && legal.grievanceEmail
    ? [
        {
          title: "Grievance Officer",
          paragraphs: [
            `If you have a complaint about how your personal information is handled, write to our Grievance Officer, ${legal.grievanceName}, at ${legal.grievanceEmail}. We aim to respond within 30 days.`,
          ],
        },
      ]
    : []),
];

export default function Privacy() {
  return (
    <LegalPage
      metaTitle="Privacy Policy"
      metaDescription={`How ${name} collects, uses and protects personal information, including photos and face search.`}
      icon={ShieldCheck}
      title="Privacy Policy"
      intro={`What ${name} collects, why, who sees it, and the choices you have.`}
      updated={legal.updated}
      sections={SECTIONS}
    />
  );
}
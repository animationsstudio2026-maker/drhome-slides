import type { Metadata } from "next";

export const metadata: Metadata = { title: "Privacy Policy · PostPilot" };

export default function PrivacyPage() {
  return (
    <>
      <h1 className="text-xl font-semibold">Privacy Policy</h1>
      <p>
        PostPilot is a private tool that its owner runs on their own server to schedule and publish
        their own videos and photos to their own TikTok, Instagram and YouTube accounts. It is not a
        public service and has no other users.
      </p>
      <h2 className="font-semibold">What it stores</h2>
      <ul className="list-disc space-y-1 pl-5">
        <li>The owner&apos;s sign-in details, with the password stored only as a hash.</li>
        <li>
          Access tokens for the connected accounts, encrypted at rest. They are used only to publish
          the owner&apos;s posts and to read the owner&apos;s own post statistics.
        </li>
        <li>The videos, photos, captions and schedule that the owner adds, and the results of each post.</li>
      </ul>
      <h2 className="font-semibold">What it does with it</h2>
      <p>
        The data is used only to publish the owner&apos;s content to the owner&apos;s accounts and to show the
        owner how those posts perform. It is not sold, shared with third parties, used for
        advertising, or used to train any model. Data goes only to the platform the owner chose to post
        to, through that platform&apos;s official API.
      </p>
      <h2 className="font-semibold">Deleting it</h2>
      <p>
        The owner can disconnect any account in the app at any time, which removes its stored tokens.
        The owner can also revoke access from the platform&apos;s own security settings, and delete any
        post, file or the whole database from their server.
      </p>
    </>
  );
}

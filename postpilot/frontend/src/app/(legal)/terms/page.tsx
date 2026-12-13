import type { Metadata } from "next";

export const metadata: Metadata = { title: "Terms of Service · PostPilot" };

export default function TermsPage() {
  return (
    <>
      <h1 className="text-xl font-semibold">Terms of Service</h1>
      <p>
        PostPilot is a private, self-hosted tool used by its owner to schedule and publish their own
        content to their own TikTok, Instagram and YouTube accounts. It is not offered to the public.
      </p>
      <ul className="list-disc space-y-1 pl-5">
        <li>It posts only content the owner has added, to accounts the owner has connected.</li>
        <li>
          It uses the platforms&apos; official APIs and follows their rules and limits. It does not
          work around rate limits or quotas and does not create fake engagement.
        </li>
        <li>
          The owner is responsible for the content they post and for following each platform&apos;s own
          terms and community guidelines.
        </li>
        <li>The software is provided as is, without warranty.</li>
      </ul>
      <p>
        See the <a className="underline" href="/privacy">Privacy Policy</a> for how data is handled.
      </p>
    </>
  );
}

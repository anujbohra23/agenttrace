"use client";

// P4-C: Settings → Your API keys (members limited to their own sources). See components/settings/MemberKeys.tsx.
import { PageHeader } from "@/components/ui";
import { MemberKeys } from "@/components/settings/MemberKeys";

export default function MemberKeysPage() {
  return (<><PageHeader title="Your API keys" description="SDK and runner keys for the sources assigned to you. Each key can send and read only those sources' records." />
    <MemberKeys /></>);
}

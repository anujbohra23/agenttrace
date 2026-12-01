import Link from "next/link";

// W0: the standard not-found state (unknown URL). Detail pages show their own error state for unknown records.
export default function NotFound() {
  return (
    <div className="flex flex-col items-center justify-center gap-2 px-6 py-24 text-center">
      <h1 className="text-lg font-semibold">Page not found</h1>
      <p className="max-w-md text-sm text-muted">There is no page at this address. Bookmarked pages from earlier versions keep their addresses.</p>
      <Link href="/" className="mt-2 text-sm font-medium text-accent hover:underline">Go to the overview</Link>
    </div>
  );
}

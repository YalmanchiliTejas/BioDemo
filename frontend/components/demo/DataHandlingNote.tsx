export function DataHandlingNote() {
  return <div className="rounded-control border border-border-hairline bg-surface-secondary p-4 text-xs leading-5 text-text-secondary">
    <p className="font-semibold text-text-primary">How your files are handled</p>
    <ul className="mt-2 list-disc space-y-1 pl-4">
      <li>Uploads are sent to the workspace backend for processing. Hosted deployments may use private storage. Guest extraction runs on the backend without hosted model calls.</li>
      {/* TODO(policy): Confirm the customer-file training policy across storage, assistant providers and improvement workflows. */}
      <li>The policy on model training with customer files is pending confirmation.</li>
      {/* TODO(policy): Confirm the deletion request process and retention of originals, backups and local caches. */}
      <li>Ask your workspace administrator about file or workspace deletion. Guest access expires after 24 hours. Uploaded originals follow separate storage retention.</li>
    </ul>
  </div>;
}

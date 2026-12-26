// The loading and error states every data view needs (spec section 15).

export function Loading({ label }: { label: string }) {
  return <p role="status">{label}</p>;
}

export function ErrorState({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div role="alert">
      <p>{message}</p>
      <button type="button" onClick={onRetry}>
        Try again
      </button>
    </div>
  );
}

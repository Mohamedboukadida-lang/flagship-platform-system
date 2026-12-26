import { type KeyboardEvent, type SubmitEvent, useState } from "react";

const MAX = 8000; // chat/schemas.py Content

export function Composer({ disabled, onSend }: { disabled: boolean; onSend: (text: string) => Promise<boolean> }) {
  const [text, setText] = useState("");

  const submit = async () => {
    const question = text.trim();
    if (!question || disabled) return;
    if (await onSend(question)) setText("");
  };

  return (
    <form
      className="composer"
      aria-label="Ask"
      onSubmit={(event: SubmitEvent) => {
        event.preventDefault();
        void submit();
      }}
    >
      <label htmlFor="composer-text">Message</label>
      <textarea
        id="composer-text"
        value={text}
        maxLength={MAX}
        rows={3}
        aria-describedby="composer-hint"
        onChange={(event) => {
          setText(event.target.value);
        }}
        onKeyDown={(event: KeyboardEvent<HTMLTextAreaElement>) => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            void submit();
          }
        }}
      />
      <span id="composer-hint" className="hint">
        Enter sends, Shift+Enter starts a new line.
      </span>
      <button type="submit" disabled={disabled || !text.trim()}>
        Send
      </button>
    </form>
  );
}

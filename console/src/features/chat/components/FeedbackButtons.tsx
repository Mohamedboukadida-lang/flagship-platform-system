import { useState } from "react";

import { useFeedback } from "../hooks";

export function FeedbackButtons({ messageId }: { messageId: string }) {
  const feedback = useFeedback(messageId);
  // The API does not return given feedback with history, so this shows this visit's choice.
  const [given, setGiven] = useState<"up" | "down" | null>(null);
  const rate = (rating: "up" | "down") => {
    feedback.mutate(rating, {
      onSuccess: () => {
        setGiven(rating);
      },
    });
  };
  return (
    <div className="feedback" role="group" aria-label="Was this answer helpful?">
      <button type="button" aria-pressed={given === "up"} disabled={feedback.isPending} onClick={() => { rate("up"); }}>
        Helpful
      </button>
      <button type="button" aria-pressed={given === "down"} disabled={feedback.isPending} onClick={() => { rate("down"); }}>
        Not helpful
      </button>
      {feedback.isError ? <span role="alert">The feedback could not be saved.</span> : null}
    </div>
  );
}

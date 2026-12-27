// The API gave no answer in time. A TypeError, as fetch's own network failure is.
export class TimedOutError extends TypeError {}

// A refusal that stays the same when the request is sent again.
export function isFinalStatus(status: number): boolean {
  return status >= 400 && status < 500 && ![408, 425, 429].includes(status);
}

// The learner of this tab may have changed since the request began, so its result is no answer for anybody.
export class SessionChangedError extends Error {
  constructor(message: string, readonly sent: boolean) { super(message); }
}

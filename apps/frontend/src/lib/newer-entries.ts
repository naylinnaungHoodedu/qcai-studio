import { hashKey } from "@tanstack/react-query";

// A learner can change a form while its save runs. After the save the form shows `saved` (often an empty form), except
// the entries that are no longer the ones that were sent: those stay.
export function keepNewerEntries<Form extends object>(current: Form, sent: Form, saved: Form): Form {
  const kept = { ...saved };
  for (const name of Object.keys(current) as Array<keyof Form>) {
    if (!Object.is(current[name], sent[name])) {
      kept[name] = current[name];
    }
  }
  return kept;
}

// By value: hashKey is JSON.stringify with the names in a fixed order.
export function hasNewerEntries(current: object, saved: object): boolean {
  return hashKey([current]) !== hashKey([saved]);
}

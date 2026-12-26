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

export function hasNewerEntries(current: object, saved: object): boolean {
  return JSON.stringify(current) !== JSON.stringify(saved);
}

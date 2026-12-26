// The API keeps times in UTC, but with SQLite it sends them without a zone. JavaScript would read those as local time.
export function withZone(value: string): string {
  return /T\d\d:\d\d[\d:.]*$/.test(value) ? `${value}Z` : value;
}

// The text for a time where the reader's own zone is not known. A value that is not a time stays as it came.
export function utcText(value: string): string {
  const time = new Date(withZone(value)).toJSON();
  return time ? `${time.slice(0, 16).replace("T", " ")} UTC` : value;
}

// The 13 Greek regions (NUTS 2), as shown in pickers and on the map.
export type GreekRegion = { code: string; name: string; shortName: string };

export const GREEK_REGIONS: GreekRegion[] = [
  { code: "EL30", name: "Αττική", shortName: "Αττική" },
  { code: "EL41", name: "Βόρειο Αιγαίο", shortName: "Β. Αιγαίο" },
  { code: "EL42", name: "Νότιο Αιγαίο", shortName: "Ν. Αιγαίο" },
  { code: "EL43", name: "Κρήτη", shortName: "Κρήτη" },
  { code: "EL51", name: "Ανατολική Μακεδονία και Θράκη", shortName: "Αν. Μακεδονία" },
  { code: "EL52", name: "Κεντρική Μακεδονία", shortName: "Κ. Μακεδονία" },
  { code: "EL53", name: "Δυτική Μακεδονία", shortName: "Δ. Μακεδονία" },
  { code: "EL54", name: "Ήπειρος", shortName: "Ήπειρος" },
  { code: "EL61", name: "Θεσσαλία", shortName: "Θεσσαλία" },
  { code: "EL62", name: "Ιόνια Νησιά", shortName: "Ιόνια" },
  { code: "EL63", name: "Δυτική Ελλάδα", shortName: "Δ. Ελλάδα" },
  { code: "EL64", name: "Στερεά Ελλάδα", shortName: "Στερεά" },
  { code: "EL65", name: "Πελοπόννησος", shortName: "Πελοπόννησος" },
];

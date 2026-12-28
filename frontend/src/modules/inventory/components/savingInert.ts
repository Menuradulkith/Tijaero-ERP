/**
 * Props for a form's container while its save is running: nothing in it can be clicked or typed in,
 * so a change made after Save cannot be lost when the saved record is loaded back.
 * (React 18 passes `inert` through as a plain attribute, hence the empty string.)
 */
export const savingInert = (saving: boolean) => (saving ? { inert: "", "aria-busy": true } : {});

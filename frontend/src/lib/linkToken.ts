/** The shape of the tokens in guest links (/respond/<token>, /scan/<token>).
 * A token from the address bar is checked against it before it is put into
 * an API path, so a crafted link cannot point the request elsewhere. */
export const TOKEN_SHAPE = /^[A-Za-z0-9_-]{8,128}$/;

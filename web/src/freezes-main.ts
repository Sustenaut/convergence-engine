// /static/freezes.js: the freezes page's script (freezes.ts), started on the page as served.
import { start } from "./freezes";

start(document, window.fetch.bind(window));

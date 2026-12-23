// Where the data comes from is decided at build time:
//   VITE_STATIC_DATA=./data  -> files written by the scheduled job (GitHub Pages)
//   not set                  -> the FastAPI server
import * as server from "./serverApi.js";
import { createStaticApi } from "./staticApi.js";

const STATIC_DATA = import.meta.env.VITE_STATIC_DATA;
const api = STATIC_DATA ? createStaticApi(STATIC_DATA) : server;

export const IS_STATIC = Boolean(STATIC_DATA);
export const {
  buildExportUrl,
  fetchEvents,
  fetchSignals,
  fetchCountryStats,
  fetchQuality,
  fetchCompanyTimeline,
  fetchMeta,
  fetchSourceHealth,
  fetchStats,
  fetchCompanies,
  fetchCompanyDetail,
  fetchTrends,
} = api;

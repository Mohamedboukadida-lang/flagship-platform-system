import type { components } from "./schema";

type Schemas = components["schemas"];

export type Me = Schemas["MeOut"];
export type TenantMembership = Schemas["TenantMembershipOut"];
export type Collection = Schemas["CollectionOut"];
export type CollectionPage = Schemas["CollectionPage"];
export type DocumentRow = Schemas["DocumentOut"];
export type DocumentPage = Schemas["DocumentPage"];
export type DocumentRegistered = Schemas["DocumentRegistered"];
export type Thread = Schemas["ThreadOut"];
export type ThreadPage = Schemas["ThreadPage"];
export type Message = Schemas["MessageOut"];
export type MessagePage = Schemas["MessagePage"];
export type Citation = Schemas["CitationOut"];
export type Passage = Schemas["PassageOut"];
export type TraceSummary = Schemas["TraceSummary"];
export type TracePage = Schemas["TracePage"];
export type Trace = Schemas["TraceOut"];
export type Span = Schemas["SpanOut"];
export type FailureCode = Schemas["FailureCode"];
export type Candidate = Schemas["CandidateOut"];

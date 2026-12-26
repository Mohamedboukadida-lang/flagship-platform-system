import type { components } from "./schema";

type Schemas = components["schemas"];

export type Me = Schemas["MeOut"];
export type TenantMembership = Schemas["TenantMembershipOut"];
export type Collection = Schemas["CollectionOut"];
export type CollectionPage = Schemas["CollectionPage"];
export type DocumentRow = Schemas["DocumentOut"];
export type DocumentPage = Schemas["DocumentPage"];
export type DocumentRegistered = Schemas["DocumentRegistered"];

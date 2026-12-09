-- Add accounting references and preserve existing purchase rows.
ALTER TABLE marketplace_listings ADD COLUMN IF NOT EXISTS required_attribute varchar(128);
ALTER TABLE marketplace_listings ADD COLUMN IF NOT EXISTS accounting_quantity jsonb;
ALTER TABLE marketplace_purchases ADD COLUMN IF NOT EXISTS accounting_ref varchar(128);
ALTER TABLE marketplace_purchases ADD COLUMN IF NOT EXISTS accounting_quantity jsonb;
ALTER TABLE marketplace_purchases ADD COLUMN IF NOT EXISTS accounting_backend varchar(16);
ALTER TABLE marketplace_purchases ADD COLUMN IF NOT EXISTS accounting_expires_at bigint;
UPDATE marketplace_listings SET required_attribute='military'
 WHERE metadata->>'requires_military'='true' AND required_attribute IS NULL;
UPDATE marketplace_purchases SET accounting_ref='legacy-purchase:'||id::text,
 accounting_backend='legacy' WHERE accounting_ref IS NULL;
CREATE TABLE IF NOT EXISTS marketplace_accounting_requests (
 tenant_id text NOT NULL, subject_id text NOT NULL, request_id uuid NOT NULL,
 state jsonb NOT NULL, PRIMARY KEY(tenant_id,subject_id,request_id)
);
ALTER TABLE marketplace_accounting_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE marketplace_accounting_requests FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid='marketplace_accounting_requests'::regclass AND polname='request_scope') THEN
 CREATE POLICY request_scope ON marketplace_accounting_requests
 USING (tenant_id=current_setting('app.current_tenant_id',true) AND subject_id=current_setting('app.current_subject_id',true))
 WITH CHECK (tenant_id=current_setting('app.current_tenant_id',true) AND subject_id=current_setting('app.current_subject_id',true));
 END IF;
END $$;
CREATE TABLE IF NOT EXISTS accounting_scope_state (
 tenant_id text NOT NULL, subject_id text NOT NULL, state jsonb NOT NULL,
 PRIMARY KEY(tenant_id,subject_id)
);

-- Keep old writers/readers usable while the explicit attribute field expands.
CREATE OR REPLACE FUNCTION marketplace_attribute_compat() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='INSERT' THEN
  IF NEW.required_attribute IS NULL AND NEW.metadata->>'requires_military'='true' THEN NEW.required_attribute='military'; END IF;
 ELSIF NEW.metadata IS DISTINCT FROM OLD.metadata AND NEW.required_attribute IS NOT DISTINCT FROM OLD.required_attribute THEN
  IF NEW.metadata->>'requires_military'='true' THEN NEW.required_attribute=coalesce(OLD.required_attribute,'military');
  ELSE NEW.required_attribute=NULL; END IF;
 END IF;
 IF NEW.required_attribute IS NOT NULL THEN
  NEW.metadata=jsonb_set(coalesce(NEW.metadata,'{}'::jsonb),'{requires_military}','true'::jsonb);
 ELSE NEW.metadata=coalesce(NEW.metadata,'{}'::jsonb)-'requires_military'; END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS marketplace_attribute_compat ON marketplace_listings;
CREATE TRIGGER marketplace_attribute_compat BEFORE INSERT OR UPDATE ON marketplace_listings
 FOR EACH ROW EXECUTE FUNCTION marketplace_attribute_compat();

CREATE OR REPLACE FUNCTION marketplace_purchase_compat() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE required text; checked jsonb;
BEGIN
 SELECT required_attribute INTO required FROM marketplace_listings
  WHERE tenant_id=NEW.tenant_id AND id=NEW.listing_id FOR SHARE;
 IF required IS NOT NULL THEN
  checked=nullif(current_setting('app.marketplace_attribute_checked',true),'')::jsonb;
  IF checked IS DISTINCT FROM jsonb_build_object('tenant',NEW.tenant_id::text,
      'listing',NEW.listing_id::text,'buyer',NEW.buyer_id::text,'attribute',required) THEN
   RAISE EXCEPTION 'Exact listing attribute must be checked by a compatible purchase writer' USING ERRCODE='42501';
  END IF;
 END IF;
 IF NEW.accounting_ref IS NULL THEN
  NEW.accounting_ref='legacy-purchase:'||NEW.id::text;
  NEW.accounting_backend='legacy';
 END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS marketplace_purchase_compat ON marketplace_purchases;
CREATE TRIGGER marketplace_purchase_compat BEFORE INSERT ON marketplace_purchases
 FOR EACH ROW EXECUTE FUNCTION marketplace_purchase_compat();

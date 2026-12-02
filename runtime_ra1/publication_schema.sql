CREATE TABLE ra1_fixture_catalog(project text NOT NULL REFERENCES rt_projects(project),id text NOT NULL,
    payload jsonb NOT NULL,digest text NOT NULL,PRIMARY KEY(project,id));
CREATE TABLE ra1_derivation_registry(project text NOT NULL,fixture_id text NOT NULL,
    payload jsonb NOT NULL,digest text NOT NULL,PRIMARY KEY(project,fixture_id),
    FOREIGN KEY(project,fixture_id) REFERENCES ra1_fixture_catalog(project,id));
CREATE TABLE ra1_budget_accounts(project text NOT NULL,run_id text NOT NULL,policy_version integer NOT NULL,
    input_capacity bigint NOT NULL CHECK(input_capacity>=0),output_capacity bigint NOT NULL CHECK(output_capacity>=0),
    input_reserved bigint NOT NULL DEFAULT 0 CHECK(input_reserved>=0),output_reserved bigint NOT NULL DEFAULT 0 CHECK(output_reserved>=0),
    input_consumed bigint NOT NULL DEFAULT 0 CHECK(input_consumed>=0),output_consumed bigint NOT NULL DEFAULT 0 CHECK(output_consumed>=0),
    incident boolean NOT NULL DEFAULT false,PRIMARY KEY(project,run_id,policy_version),
    FOREIGN KEY(project,run_id) REFERENCES rt_runs(project,id),
    FOREIGN KEY(project,policy_version) REFERENCES ra1_policies(project,version),
    CHECK(input_reserved+input_consumed<=input_capacity AND output_reserved+output_consumed<=output_capacity));
CREATE TABLE ra1_attempts(project text NOT NULL,run_id text NOT NULL,id text NOT NULL,
    assignment text NOT NULL,policy_version integer NOT NULL,gateway text NOT NULL REFERENCES ra1_gateways(id),
    gateway_epoch bigint NOT NULL,owner text NOT NULL,offer_ref jsonb NOT NULL,offer_digest text NOT NULL,
    binding jsonb NOT NULL,deadline timestamptz NOT NULL,version integer NOT NULL CHECK(version>=1),
    state text NOT NULL CHECK(state IN('admitted','release_claimed','candidate_ready','accounting_unresolved','refused','incomplete','malformed','unsupported','provider_error','unresolved_send','accepted','published')),intent_open boolean NOT NULL CHECK(intent_open IN(true,false)),
    PRIMARY KEY(project,run_id,id),UNIQUE(project,run_id,assignment),UNIQUE(project,run_id),
    FOREIGN KEY(project,run_id,policy_version) REFERENCES ra1_budget_accounts(project,run_id,policy_version));
CREATE TABLE ra1_private_receipts(audience text NOT NULL,actor text NOT NULL,epoch bigint NOT NULL,
    project text NOT NULL,key text NOT NULL,operation text NOT NULL,body_digest text NOT NULL,result jsonb NOT NULL,
    PRIMARY KEY(audience,actor,epoch,project,key));
CREATE TABLE ra1_release_claims(project text NOT NULL,run_id text NOT NULL,attempt_id text NOT NULL,
    release_id text NOT NULL UNIQUE,request_ref jsonb NOT NULL,frame_sha256 text NOT NULL,
    frame_bytes integer NOT NULL CHECK(frame_bytes>0 AND frame_bytes<=65536),owner text NOT NULL,
    PRIMARY KEY(project,run_id,attempt_id),FOREIGN KEY(project,run_id,attempt_id) REFERENCES ra1_attempts(project,run_id,id));
CREATE TABLE ra1_sink_receipts(project text NOT NULL,run_id text NOT NULL,attempt_id text NOT NULL,
    release_id text NOT NULL UNIQUE REFERENCES ra1_release_claims(release_id),receipt_id text NOT NULL UNIQUE,
    payload jsonb NOT NULL,digest text NOT NULL,PRIMARY KEY(project,run_id,attempt_id),
    FOREIGN KEY(project,run_id,attempt_id) REFERENCES ra1_attempts(project,run_id,id));
CREATE TABLE ra1_usage_ledger(project text NOT NULL,run_id text NOT NULL,attempt_id text NOT NULL,
    status text NOT NULL CHECK(status IN('pending','reconciled','incident')),settled jsonb,
    PRIMARY KEY(project,run_id,attempt_id),FOREIGN KEY(project,run_id,attempt_id) REFERENCES ra1_attempts(project,run_id,id));
CREATE TABLE ra1_usage_enrollments(id text PRIMARY KEY,project text NOT NULL,run_id text NOT NULL,attempt_id text NOT NULL,
    release_id text NOT NULL REFERENCES ra1_release_claims(release_id),owner text NOT NULL,offer_digest text NOT NULL,
    invocation_id text NOT NULL,payload_ref jsonb NOT NULL,digest text NOT NULL,
    FOREIGN KEY(project,run_id,attempt_id) REFERENCES ra1_attempts(project,run_id,id));
CREATE TABLE ra1_sink_provenance(receipt_id text PRIMARY KEY REFERENCES ra1_sink_receipts(receipt_id),
    release_id text NOT NULL,digest text NOT NULL);
CREATE FUNCTION ra1_anchor_sink_receipt() RETURNS trigger LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    INSERT INTO ra1_sink_provenance VALUES(NEW.receipt_id,NEW.release_id,NEW.digest);
    RETURN NEW;
END;
$$;
CREATE TRIGGER ra1_anchor_sink AFTER INSERT ON ra1_sink_receipts FOR EACH ROW EXECUTE FUNCTION ra1_anchor_sink_receipt();
CREATE TABLE ra1_usage_observations(id text PRIMARY KEY,project text NOT NULL,run_id text NOT NULL,attempt_id text NOT NULL,
    enrollment_id text NOT NULL UNIQUE REFERENCES ra1_usage_enrollments(id),source_digest text NOT NULL,
    consumed boolean NOT NULL DEFAULT false,result_version integer,result_status text,result_error text,
    FOREIGN KEY(project,run_id,attempt_id) REFERENCES ra1_attempts(project,run_id,id),
    CHECK(result_status IS NULL OR result_status IN('pending','reconciled','incident')),
    CHECK(result_error IS NULL OR result_error IN('E_INTEGRITY','E_BUDGET')));
CREATE TABLE ra1_response_enrollments(id text PRIMARY KEY,project text NOT NULL,run_id text NOT NULL,attempt_id text NOT NULL,
    release_id text NOT NULL,owner text NOT NULL,offer_digest text NOT NULL,sink_digest text NOT NULL,
    payload_ref jsonb NOT NULL,digest text NOT NULL,UNIQUE(project,run_id,attempt_id),
    FOREIGN KEY(project,run_id,attempt_id) REFERENCES ra1_attempts(project,run_id,id));
CREATE TABLE ra1_response_observations(id text PRIMARY KEY,project text NOT NULL,run_id text NOT NULL,attempt_id text NOT NULL,
    enrollment_id text NOT NULL UNIQUE REFERENCES ra1_response_enrollments(id),source_digest text NOT NULL,
    consumed boolean NOT NULL DEFAULT false,UNIQUE(project,run_id,attempt_id),
    FOREIGN KEY(project,run_id,attempt_id) REFERENCES ra1_attempts(project,run_id,id));
CREATE TABLE ra1_response_records(project text NOT NULL,run_id text NOT NULL,attempt_id text NOT NULL,
    observation_id text NOT NULL UNIQUE REFERENCES ra1_response_observations(id),payload_ref jsonb NOT NULL,digest text NOT NULL,
    version integer NOT NULL,state text NOT NULL,error text CHECK(error IN('E_INTEGRITY','E_BUDGET')),
    PRIMARY KEY(project,run_id,attempt_id),FOREIGN KEY(project,run_id,attempt_id) REFERENCES ra1_attempts(project,run_id,id));
CREATE TABLE ra1_record_provenance(project text NOT NULL,run_id text NOT NULL,attempt_id text NOT NULL,
    observation_id text NOT NULL,payload_digest text NOT NULL,version integer NOT NULL,state text NOT NULL,error text,
    PRIMARY KEY(project,run_id,attempt_id),FOREIGN KEY(project,run_id,attempt_id) REFERENCES ra1_response_records(project,run_id,attempt_id));
CREATE FUNCTION ra1_anchor_response_record() RETURNS trigger LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    INSERT INTO ra1_record_provenance VALUES(NEW.project,NEW.run_id,NEW.attempt_id,NEW.observation_id,NEW.digest,NEW.version,NEW.state,NEW.error);
    RETURN NEW;
END;
$$;
CREATE TRIGGER ra1_anchor_record AFTER INSERT ON ra1_response_records FOR EACH ROW EXECUTE FUNCTION ra1_anchor_response_record();
CREATE TABLE ra1_acceptances(project text NOT NULL,run_id text NOT NULL,attempt_id text NOT NULL,
    assessor text NOT NULL,epoch bigint NOT NULL,request_digest text NOT NULL,record_digest text NOT NULL,
    payload_ref jsonb NOT NULL,digest text NOT NULL,attempt_version integer NOT NULL,
    PRIMARY KEY(project,run_id,attempt_id),FOREIGN KEY(project,run_id,attempt_id) REFERENCES ra1_attempts(project,run_id,id));
CREATE TABLE ra1_acceptance_provenance(project text NOT NULL,run_id text NOT NULL,attempt_id text NOT NULL,
    assessor text NOT NULL,epoch bigint NOT NULL,request_digest text NOT NULL,record_digest text NOT NULL,
    payload_ref jsonb NOT NULL,digest text NOT NULL,attempt_version integer NOT NULL,
    PRIMARY KEY(project,run_id,attempt_id),FOREIGN KEY(project,run_id,attempt_id) REFERENCES ra1_acceptances(project,run_id,attempt_id));
CREATE FUNCTION ra1_anchor_acceptance() RETURNS trigger LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    INSERT INTO ra1_acceptance_provenance VALUES(NEW.*);
    RETURN NEW;
END;
$$;
CREATE TRIGGER ra1_anchor_acceptance AFTER INSERT ON ra1_acceptances FOR EACH ROW EXECUTE FUNCTION ra1_anchor_acceptance();
CREATE TABLE ra1_assignment_provenance(project text NOT NULL,run_id text NOT NULL,attempt_id text NOT NULL,
    assignment text NOT NULL,fence bigint NOT NULL,worker text NOT NULL,epoch bigint NOT NULL,
    lease_digest text NOT NULL,effect_nonce text NOT NULL,grant_id text NOT NULL,owner text NOT NULL,
    owner_epoch bigint NOT NULL,snapshot text NOT NULL,config_version integer NOT NULL,policy_version integer NOT NULL,
    PRIMARY KEY(project,run_id,attempt_id),FOREIGN KEY(project,run_id,attempt_id) REFERENCES ra1_attempts(project,run_id,id));
CREATE FUNCTION ra1_anchor_assignment() RETURNS trigger LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    INSERT INTO ra1_assignment_provenance SELECT NEW.project,NEW.run_id,NEW.id,
        r.assignment,r.fence,r.worker,r.worker_epoch,r.lease_hash,r.effect_nonce,r.grant_id,r.owner,
        r.user_epoch,r.snapshot,r.config_version,r.policy_version FROM rt_runs r WHERE (r.project,r.id)=(NEW.project,NEW.run_id);
    RETURN NEW;
END;
$$;
CREATE TRIGGER ra1_anchor_assignment AFTER INSERT ON ra1_attempts FOR EACH ROW EXECUTE FUNCTION ra1_anchor_assignment();
CREATE TABLE ra1_publications(project text NOT NULL,run_id text NOT NULL,attempt_id text NOT NULL,
    worker text NOT NULL,epoch bigint NOT NULL,request_digest text NOT NULL,acceptance_digest text NOT NULL,
    payload_ref jsonb NOT NULL,digest text NOT NULL,attempt_version integer NOT NULL,
    PRIMARY KEY(project,run_id,attempt_id),FOREIGN KEY(project,run_id,attempt_id) REFERENCES ra1_acceptances(project,run_id,attempt_id));
CREATE TABLE ra1_publication_provenance(LIKE ra1_publications INCLUDING ALL);
ALTER TABLE ra1_publication_provenance ADD FOREIGN KEY(project,run_id,attempt_id) REFERENCES ra1_publications(project,run_id,attempt_id);
CREATE FUNCTION ra1_anchor_publication() RETURNS trigger LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    INSERT INTO ra1_publication_provenance VALUES(NEW.*);
    RETURN NEW;
END;
$$;
CREATE TRIGGER ra1_anchor_publication AFTER INSERT ON ra1_publications FOR EACH ROW EXECUTE FUNCTION ra1_anchor_publication();
CREATE TABLE ra1_report_provenance(project text NOT NULL,run_id text NOT NULL,payload jsonb NOT NULL,
    PRIMARY KEY(project,run_id),FOREIGN KEY(project,run_id) REFERENCES rt_reports(project,run_id));
CREATE FUNCTION ra1_anchor_report() RETURNS trigger LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    INSERT INTO ra1_report_provenance VALUES(NEW.project,NEW.run_id,to_jsonb(NEW));
    RETURN NEW;
END;
$$;
CREATE TRIGGER ra1_anchor_report AFTER INSERT ON rt_reports FOR EACH ROW EXECUTE FUNCTION ra1_anchor_report();

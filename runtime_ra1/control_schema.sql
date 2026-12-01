CREATE TABLE ra1_gateways(id text PRIMARY KEY,epoch bigint NOT NULL CHECK(epoch>0),
    projects jsonb NOT NULL CHECK(jsonb_typeof(projects)='array'),enabled boolean NOT NULL);
CREATE TABLE ra1_gateway_credentials(digest text PRIMARY KEY,gateway text NOT NULL REFERENCES ra1_gateways(id),
    epoch bigint NOT NULL CHECK(epoch>0),expires timestamptz NOT NULL);
CREATE TABLE ra1_policies(project text NOT NULL REFERENCES rt_projects(project),version integer NOT NULL CHECK(version>0),
    base_config integer NOT NULL,base_policy integer NOT NULL,payload jsonb NOT NULL,digest text NOT NULL,
    PRIMARY KEY(project,version));
CREATE TABLE ra1_policy_heads(project text PRIMARY KEY,version integer NOT NULL,
    FOREIGN KEY(project,version) REFERENCES ra1_policies(project,version));
CREATE TABLE ra1_capabilities(project text NOT NULL REFERENCES rt_projects(project),port text NOT NULL,
    route_selector text NOT NULL,model_selector text NOT NULL,enrollment_selector text NOT NULL,
    response_models jsonb NOT NULL,require_model_echo boolean NOT NULL,derivation_profile text NOT NULL,
    PRIMARY KEY(project,port,route_selector,model_selector,enrollment_selector));
CREATE TABLE ra1_source_approvals(project text NOT NULL REFERENCES rt_projects(project),id text NOT NULL,
    sha256 text NOT NULL,byte_length integer NOT NULL CHECK(byte_length>=0),revision text NOT NULL,
    derivation_profile text NOT NULL,PRIMARY KEY(project,id));

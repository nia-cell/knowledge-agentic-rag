CREATE TABLE IF NOT EXISTS tenants (
 id VARCHAR(36) PRIMARY KEY, name VARCHAR(100) NOT NULL UNIQUE,
 acl_version BIGINT NOT NULL DEFAULT 1, default_kb BINARY(16)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS departments (
 id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36) NOT NULL, name VARCHAR(100) NOT NULL,
 UNIQUE(tenant_id,name), FOREIGN KEY(tenant_id) REFERENCES tenants(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS department_members (
 department_id VARCHAR(36) NOT NULL, user_id VARCHAR(36) NOT NULL,
 PRIMARY KEY(department_id,user_id), INDEX member_idx(user_id),
 FOREIGN KEY(department_id) REFERENCES departments(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS document_policy (
 document_id BINARY(16) PRIMARY KEY, owner_id VARCHAR(36),
 visibility VARCHAR(12) NOT NULL DEFAULT 'private', revision BIGINT NOT NULL DEFAULT 1,
 FOREIGN KEY(document_id) REFERENCES documents(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS document_grants (
 document_id BINARY(16) NOT NULL, subject_type VARCHAR(12) NOT NULL, subject_id VARCHAR(36) NOT NULL,
 PRIMARY KEY(document_id,subject_type,subject_id), INDEX grantee_idx(subject_type,subject_id),
 FOREIGN KEY(document_id) REFERENCES document_policy(document_id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS permission_logs (
 id BIGINT PRIMARY KEY AUTO_INCREMENT, tenant_id VARCHAR(36) NOT NULL, actor_id VARCHAR(36) NOT NULL,
 resource_id VARCHAR(36) NOT NULL, action_name VARCHAR(32) NOT NULL, changes JSON NOT NULL,
 created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6), INDEX audit_idx(tenant_id,id)
) ENGINE=InnoDB;

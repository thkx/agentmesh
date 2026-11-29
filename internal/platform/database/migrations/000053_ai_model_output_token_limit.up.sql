ALTER TABLE ai_models
    ADD COLUMN max_output_tokens INTEGER NOT NULL DEFAULT 0
        CHECK (max_output_tokens >= 0);

-- Where a message opens in Gmail: its conversation, in the account that holds it. NULL
-- where the server is not Gmail or gave no conversation id.
ALTER TABLE mail_messages ADD COLUMN link TEXT;

-- Gmail's tab for each inbox message, so Today's mail panel can leave out Promotions and
-- Social the way Gmail sorted them. NULL where the server has no tabs or the message is in
-- none of them.
ALTER TABLE mail_messages ADD COLUMN tab TEXT
    CHECK (tab IN ('primary', 'social', 'promotions', 'updates', 'forums'));

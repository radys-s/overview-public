-- Whether the notice's button was pressed: 1 opened, 0 closed or let expire. Notices sent
-- before this column existed stay NULL (not known).
ALTER TABLE notices ADD COLUMN opened INTEGER CHECK (opened IN (0, 1));

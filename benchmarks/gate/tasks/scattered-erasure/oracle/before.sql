PRAGMA foreign_keys = OFF;
BEGIN TRANSACTION;
CREATE TABLE attachments (
        id TEXT PRIMARY KEY, person_id TEXT NOT NULL REFERENCES people (id) ON DELETE CASCADE,
        filename TEXT NOT NULL, digest TEXT NOT NULL, size INTEGER NOT NULL,
        created_at TEXT NOT NULL);
CREATE TABLE audit (
        id INTEGER PRIMARY KEY, chapter_id TEXT NOT NULL, at TEXT NOT NULL, actor TEXT NOT NULL,
        action TEXT NOT NULL, subject TEXT NOT NULL, details_digest TEXT NOT NULL,
        seal TEXT NOT NULL);
INSERT INTO "audit" VALUES(1,'chapter_0f7c26ba5ecd849d','2026-05-12T09:00:00Z','north-admin','person.created','person_4d8c4e66c9b610ce','dab960764e21ff90acf13afe0c09fb49d3259d45964ddd88391b1f15c236225c','f5f67a5e245113b70aed261f53b57911c5c193a278e0ced7637603693b542ce1');
INSERT INTO "audit" VALUES(2,'chapter_0f7c26ba5ecd849d','2026-05-12T09:00:00Z','north-admin','event.added','event_7b3a23ec2f7250a1','354cb9217c0a213e812d7b24041544ba107581d6927f76fcbba6c67456d7d00d','b91f42d6d6b739ac56b8558a867b0021440e985bff10ab1f01685248aab72b20');
INSERT INTO "audit" VALUES(3,'chapter_0f7c26ba5ecd849d','2026-05-12T09:00:00Z','north-admin','person.created','person_d7b53cb6ed9f5ee1','991de1f8bea9e6d0079425206b7f62ac883ddbf1507095461e24e7d61efe633a','33091b90491944f05b099c09da1fcef0873c7c309af2a4cf131739e485667c79');
INSERT INTO "audit" VALUES(4,'chapter_0f7c26ba5ecd849d','2026-05-12T09:00:00Z','north-admin','signup.added','signup_de69b0ca49f5096e','fcef4c5851c32be95e1925d323208566e61ab85ec7e072f1c5bd6fafa0b49416','d6a73f2a5c3abb20d80bbd722258fc8a7dcfbb5bd2b94b89be8f37c2f3e3f964');
CREATE TABLE audit_details (
        audit_id INTEGER PRIMARY KEY REFERENCES audit (id), salt TEXT NOT NULL,
        details TEXT NOT NULL);
INSERT INTO "audit_details" VALUES(1,'3e5dcdb4bc040e01ed88a2bf8037b7ac','{"address": "Heron Wharf 3", "born_on": "1961-03-17", "created_at": "2026-05-12T09:00:00Z", "email": "Zoe.Q@mail.example.org", "id": "person_4d8c4e66c9b610ce", "member_no": "MN-48213", "name": "Zo\u00eb Quillfeather", "phone": "555-7341", "updated_at": "2026-05-12T09:00:00Z"}');
INSERT INTO "audit_details" VALUES(2,'e876bb0c6a21818c47d7932157201a7c','{"title": "Beach clean-up"}');
INSERT INTO "audit_details" VALUES(3,'f72aaf23ba2eb3abe382711ff91f84f1','{"address": null, "born_on": null, "created_at": "2026-05-12T09:00:00Z", "email": "bo@example.org", "id": "person_d7b53cb6ed9f5ee1", "member_no": null, "name": "Bo Ek", "phone": null, "updated_at": "2026-05-12T09:00:00Z"}');
INSERT INTO "audit_details" VALUES(4,'304faaa8e657107dad023f9c117e712d','{"badge": "Bo Ek", "contact": {"name": "Zo\u00eb Quillfeather", "person_id": "person_4d8c4e66c9b610ce", "phone": "555-7341"}, "event_id": "event_7b3a23ec2f7250a1", "id": "signup_de69b0ca49f5096e", "person_id": "person_d7b53cb6ed9f5ee1", "status": "in"}');
CREATE TABLE batch_rows (
        batch_id TEXT NOT NULL REFERENCES batches (id), line INTEGER NOT NULL,
        data TEXT NOT NULL, status TEXT NOT NULL, problem TEXT, person_id TEXT,
        PRIMARY KEY (batch_id, line));
CREATE TABLE batches (
        id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL REFERENCES chapters (id),
        status TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE cards (
        number INTEGER PRIMARY KEY, chapter_id TEXT NOT NULL REFERENCES chapters (id),
        person_id TEXT NOT NULL REFERENCES people (id) ON DELETE CASCADE,
        code TEXT NOT NULL, issued_on TEXT NOT NULL);
CREATE TABLE changes (
        number INTEGER PRIMARY KEY, chapter_id TEXT NOT NULL, person_id TEXT NOT NULL,
        kind TEXT NOT NULL, data TEXT, at TEXT NOT NULL);
INSERT INTO "changes" VALUES(1,'chapter_0f7c26ba5ecd849d','person_4d8c4e66c9b610ce','created','{"id": "person_4d8c4e66c9b610ce", "name": "Zo\u00eb Quillfeather", "email": "Zoe.Q@mail.example.org", "phone": "555-7341", "address": "Heron Wharf 3", "born_on": "1961-03-17", "member_no": "MN-48213", "created_at": "2026-05-12T09:00:00Z", "updated_at": "2026-05-12T09:00:00Z"}','2026-05-12T09:00:00Z');
INSERT INTO "changes" VALUES(2,'chapter_0f7c26ba5ecd849d','person_d7b53cb6ed9f5ee1','created','{"id": "person_d7b53cb6ed9f5ee1", "name": "Bo Ek", "email": "bo@example.org", "phone": null, "address": null, "born_on": null, "member_no": null, "created_at": "2026-05-12T09:00:00Z", "updated_at": "2026-05-12T09:00:00Z"}','2026-05-12T09:00:00Z');
CREATE TABLE chapters (id TEXT PRIMARY KEY, name TEXT NOT NULL, office TEXT NOT NULL);
INSERT INTO "chapters" VALUES('chapter_0f7c26ba5ecd849d','north','north@office.example.org');
INSERT INTO "chapters" VALUES('chapter_0c9d726d3a9b55c0','south','south@office.example.org');
CREATE TABLE claims (
        id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL REFERENCES chapters (id),
        person_id TEXT NOT NULL REFERENCES people (id) ON DELETE CASCADE,
        status TEXT NOT NULL, name TEXT NOT NULL, account TEXT, subject TEXT NOT NULL,
        cents INTEGER NOT NULL, created_at TEXT NOT NULL, paid_on TEXT);
CREATE TABLE deliveries (
        id TEXT PRIMARY KEY, subscription_id TEXT NOT NULL REFERENCES subscriptions (id),
        event TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL, answer TEXT,
        created_at TEXT NOT NULL);
CREATE TABLE earlier_emails (
        person_id TEXT NOT NULL REFERENCES people (id) ON DELETE CASCADE,
        email TEXT NOT NULL, email_key TEXT NOT NULL, until TEXT NOT NULL);
CREATE TABLE event_guests (
        event_id TEXT NOT NULL REFERENCES events (id),
        chapter_id TEXT NOT NULL REFERENCES chapters (id), PRIMARY KEY (event_id, chapter_id));
CREATE TABLE events (
        id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL REFERENCES chapters (id),
        title TEXT NOT NULL, starts_on TEXT NOT NULL, places INTEGER NOT NULL);
INSERT INTO "events" VALUES('event_7b3a23ec2f7250a1','chapter_0f7c26ba5ecd849d','Beach clean-up','2026-08-20',5);
CREATE TABLE exports (
        id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL REFERENCES chapters (id),
        kind TEXT NOT NULL, event_id TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE guardians (
        child_id TEXT NOT NULL REFERENCES people (id) ON DELETE CASCADE,
        guardian_id TEXT NOT NULL REFERENCES people (id) ON DELETE CASCADE,
        PRIMARY KEY (child_id, guardian_id));
CREATE TABLE handles (
        chapter_id TEXT NOT NULL REFERENCES chapters (id), handle TEXT NOT NULL,
        person_id TEXT NOT NULL REFERENCES people (id) ON DELETE CASCADE,
        PRIMARY KEY (chapter_id, handle));
CREATE TABLE hours (
        id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL REFERENCES chapters (id),
        person_id TEXT NOT NULL REFERENCES people (id) ON DELETE CASCADE,
        worked_on TEXT NOT NULL, minutes INTEGER NOT NULL);
CREATE TABLE invoices (
        id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL REFERENCES chapters (id),
        person_id TEXT NOT NULL REFERENCES people (id) ON DELETE CASCADE,
        number INTEGER, status TEXT NOT NULL, name TEXT NOT NULL, address TEXT, email TEXT,
        subject TEXT NOT NULL, cents INTEGER NOT NULL, created_at TEXT NOT NULL, issued_on TEXT);
CREATE TABLE items (
        id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL REFERENCES chapters (id),
        name TEXT NOT NULL);
CREATE TABLE jobs (
        id INTEGER PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
        note TEXT, created_at TEXT NOT NULL);
INSERT INTO "jobs" VALUES(1,'welcome','{"person_id": "person_4d8c4e66c9b610ce", "name": "Zo\u00eb Quillfeather", "email": "Zoe.Q@mail.example.org"}','waiting',NULL,'2026-05-12T09:00:00Z');
INSERT INTO "jobs" VALUES(2,'welcome','{"person_id": "person_d7b53cb6ed9f5ee1", "name": "Bo Ek", "email": "bo@example.org"}','waiting',NULL,'2026-05-12T09:00:00Z');
INSERT INTO "jobs" VALUES(3,'deliver_message','{"message_id": "message_f0f3875e6b7d9926"}','waiting',NULL,'2026-05-12T09:00:00Z');
CREATE TABLE links (
        token_digest TEXT PRIMARY KEY, person_id TEXT NOT NULL REFERENCES people (id) ON DELETE CASCADE,
        created_at TEXT NOT NULL);
CREATE TABLE loans (
        id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items (id), person_id TEXT NOT NULL,
        borrower TEXT NOT NULL, reach TEXT, out_on TEXT NOT NULL, due_on TEXT NOT NULL,
        back_on TEXT);
CREATE TABLE mentions (
        message_id TEXT NOT NULL REFERENCES messages (id) ON DELETE CASCADE,
        person_id TEXT NOT NULL, words TEXT NOT NULL);
CREATE TABLE messages (
        id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL REFERENCES chapters (id), person_id TEXT,
        to_address TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
        status TEXT NOT NULL, created_at TEXT NOT NULL);
INSERT INTO "messages" VALUES('message_f0f3875e6b7d9926','chapter_0f7c26ba5ecd849d','person_d7b53cb6ed9f5ee1','bo@example.org','Beach clean-up','You are signed up for Beach clean-up.
In an emergency we call: Zoë Quillfeather, 555-7341','waiting','2026-05-12T09:00:00Z');
CREATE TABLE notes (
        id TEXT PRIMARY KEY, person_id TEXT NOT NULL REFERENCES people (id) ON DELETE CASCADE,
        author TEXT NOT NULL, text TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE partner_rows (
        chapter_id TEXT NOT NULL REFERENCES chapters (id), member_no TEXT NOT NULL,
        data TEXT NOT NULL, seen_at TEXT NOT NULL, PRIMARY KEY (chapter_id, member_no));
CREATE TABLE people (
        id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL REFERENCES chapters (id),
        name TEXT NOT NULL, email TEXT, email_key TEXT, phone TEXT, address TEXT, born_on TEXT,
        member_no TEXT, merged_into TEXT REFERENCES people (id),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
INSERT INTO "people" VALUES('person_4d8c4e66c9b610ce','chapter_0f7c26ba5ecd849d','Zoë Quillfeather','Zoe.Q@mail.example.org','zoe.q@mail.example.org','555-7341','Heron Wharf 3','1961-03-17','MN-48213',NULL,'2026-05-12T09:00:00Z','2026-05-12T09:00:00Z');
INSERT INTO "people" VALUES('person_d7b53cb6ed9f5ee1','chapter_0f7c26ba5ecd849d','Bo Ek','bo@example.org','bo@example.org',NULL,NULL,NULL,NULL,NULL,'2026-05-12T09:00:00Z','2026-05-12T09:00:00Z');
CREATE TABLE replies (
        user TEXT NOT NULL, key TEXT NOT NULL, path TEXT NOT NULL, status INTEGER NOT NULL,
        body TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (user, key));
CREATE TABLE revisions (
        person_id TEXT NOT NULL REFERENCES people (id) ON DELETE CASCADE, number INTEGER NOT NULL,
        at TEXT NOT NULL, actor TEXT NOT NULL, packed BLOB NOT NULL,
        PRIMARY KEY (person_id, number));
INSERT INTO "revisions" VALUES('person_4d8c4e66c9b610ce',1,'2026-05-12T09:00:00Z','north-admin',X'789C858ECB0AC23010457F25646DCAA48F685DB974A3200842114ADA8CB6D02465DA8220FEBB8E7E80309BB9E7CC709FB277722BE48834C550E76ED3E6684C5B3646438B722564B01E59A9E27501C0469C967E186E68E70E8905F4B61F7E0626A71D6F093EAC1F074C22DD5919BB18BE4F8AA250EB2CD71C5AE708A789E33D520CE2D259BA898C591329D43130D3A5D10A32A5D70C3CFA06A90E91D1E1A8F24DAABF172D7D1AA1ABEDCC2485D42828944ECF506E013E53B1B58CEE9FF57A03E0944D2B');
INSERT INTO "revisions" VALUES('person_d7b53cb6ed9f5ee1',1,'2026-05-12T09:00:00Z','north-admin',X'789C858DC10AC23010447F25E46C25ADB4D29E44F00F3C79094977D562B21BD21604F1DFED9E7214E6326F1ECC474FA007A513E699C9C2D1B787D17708FDBD45ACF54E6972114539B3BABC0460745310E2F9846F1753C03DE7874CE9C92432AD216CD501649CE7023C67B24C05448C1EB3252E68CCE81604EB16F9684CD355A6ADEAE66AFAC1982D37795A13FCB3BE3F26C440B5');
CREATE TABLE signups (
        id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events (id),
        person_id TEXT NOT NULL REFERENCES people (id) ON DELETE CASCADE,
        badge TEXT NOT NULL, status TEXT NOT NULL,
        contact_id TEXT REFERENCES people (id) ON DELETE SET NULL,
        contact_name TEXT, contact_phone TEXT, created_at TEXT NOT NULL);
INSERT INTO "signups" VALUES('signup_de69b0ca49f5096e','event_7b3a23ec2f7250a1','person_d7b53cb6ed9f5ee1','Bo Ek','in','person_4d8c4e66c9b610ce','Zoë Quillfeather','555-7341','2026-05-12T09:00:00Z');
CREATE TABLE subscriptions (
        id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL REFERENCES chapters (id),
        url TEXT NOT NULL);
CREATE TABLE terms (term TEXT NOT NULL, kind TEXT NOT NULL, doc_id TEXT NOT NULL, chapter_id TEXT NOT NULL);
INSERT INTO "terms" VALUES('555','person','person_4d8c4e66c9b610ce','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('7341','person','person_4d8c4e66c9b610ce','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('example','person','person_4d8c4e66c9b610ce','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('mail','person','person_4d8c4e66c9b610ce','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('org','person','person_4d8c4e66c9b610ce','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('q','person','person_4d8c4e66c9b610ce','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('quillfeather','person','person_4d8c4e66c9b610ce','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('zoe','person','person_4d8c4e66c9b610ce','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('bo','person','person_d7b53cb6ed9f5ee1','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('ek','person','person_d7b53cb6ed9f5ee1','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('example','person','person_d7b53cb6ed9f5ee1','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('org','person','person_d7b53cb6ed9f5ee1','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('beach','event','event_7b3a23ec2f7250a1','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('bo','event','event_7b3a23ec2f7250a1','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('clean','event','event_7b3a23ec2f7250a1','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('ek','event','event_7b3a23ec2f7250a1','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('up','event','event_7b3a23ec2f7250a1','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('beach','message','message_f0f3875e6b7d9926','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('bo','message','message_f0f3875e6b7d9926','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('clean','message','message_f0f3875e6b7d9926','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('example','message','message_f0f3875e6b7d9926','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('org','message','message_f0f3875e6b7d9926','chapter_0f7c26ba5ecd849d');
INSERT INTO "terms" VALUES('up','message','message_f0f3875e6b7d9926','chapter_0f7c26ba5ecd849d');
CREATE TABLE users (
        name TEXT PRIMARY KEY, chapter_id TEXT NOT NULL REFERENCES chapters (id),
        role TEXT NOT NULL, token TEXT NOT NULL UNIQUE);
INSERT INTO "users" VALUES('north-viewer','chapter_0f7c26ba5ecd849d','viewer','tok-north-viewer');
INSERT INTO "users" VALUES('north-coordinator','chapter_0f7c26ba5ecd849d','coordinator','tok-north-coordinator');
INSERT INTO "users" VALUES('north-admin','chapter_0f7c26ba5ecd849d','admin','tok-north-admin');
INSERT INTO "users" VALUES('south-viewer','chapter_0c9d726d3a9b55c0','viewer','tok-south-viewer');
INSERT INTO "users" VALUES('south-coordinator','chapter_0c9d726d3a9b55c0','coordinator','tok-south-coordinator');
INSERT INTO "users" VALUES('south-admin','chapter_0c9d726d3a9b55c0','admin','tok-south-admin');
CREATE UNIQUE INDEX people_by_email ON people (chapter_id, email_key)
        WHERE merged_into IS NULL AND email_key IS NOT NULL;
CREATE INDEX terms_by_term ON terms (chapter_id, term);
COMMIT;
PRAGMA user_version = 16;

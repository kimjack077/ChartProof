import "dotenv/config";
import { createBackup, listBackupSets, restoreBackup, verifyBackup } from "../src/lib/backup";
import { db } from "../src/db";
import { caseGroup } from "../src/db/schema";
(async () => {
  const r = await createBackup("manual");
  console.log(r);
  const sets = await listBackupSets();
  console.log(sets.map((s) => [s.name, s.files]));
  console.log(await verifyBackup(sets[0].name));
  console.log(await restoreBackup(sets[0].name));
  console.log((await db.select().from(caseGroup)).length, "cases after restore");
  process.exit(0);
})();

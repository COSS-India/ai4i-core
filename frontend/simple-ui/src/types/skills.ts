/** A skill: a Markdown file of instructions an agent can follow. */
export interface Skill {
  id: string;
  /** From the file's front matter (`name:`). Unique per list. */
  name: string;
  /** From the file's front matter (`description:`). */
  description: string;
  /** The whole uploaded file, front matter included. */
  content: string;
  file_name: string;
  /** UTF-8 size of `content`, in bytes. */
  size_bytes: number;
  created_at: string;
}

/** What the upload form sends: the parsed file. */
export interface SkillCreate {
  name: string;
  description: string;
  content: string;
  file_name: string;
}

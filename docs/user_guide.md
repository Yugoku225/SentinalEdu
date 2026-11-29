# SentinelEdu — Guide for Teachers and Students

SentinelEdu reads handwritten answers and proposes marks against the teacher's rubric, with evidence for
every mark. A second AI agent then checks those marks. **No mark is final, and no student sees any mark,
until a teacher approves the result and publishes it.**

Start the app with `streamlit run streamlit_app.py` and log in. Refreshing the browser logs you out.
Nothing is lost, because everything is saved; just log in again.

---

# For teachers

Your account is created by the administrator. They run `python -m sentineledu.cli create-teacher …`.

## 1. Classes & Assignments
- **Create a class.** You get a **join code**. Give it to your students; they need it to register.
  **Issue a new join code** stops the old code working. Students who already joined stay in the class.
- **➕ New assignment.** Give it an id (for example `bio_unit2`), a title, the class, instructions, a deadline,
  and whether late uploads are accepted. If the id is already used by one of your assignments, a warning
  appears as you type and the assignment can't be created. New assignments start as **drafts**, which
  students can't see.
- **Publish to students** becomes available once the assignment has a class and a rubric.
  **Close** stops uploads; students still see the assignment and their results. **Reopen** undoes it.
- **Model answers.** You can attach files for your own reference. Grading uses the rubric's model answers.
- **Co-teachers.** The owner can add another teacher by e-mail. A co-teacher can review and publish, but
  cannot add further co-teachers.

## 2. Rubric & References
- **Create** or **update** the rubric of the selected assignment. Use the **quick form**, which gives each
  question three levels (full, partial, none), or **Import JSON** for questions with several criteria;
  start from `data/rubrics/sample_rubric.json`. The page names any problem exactly, for example "criteria add
  up to 3 but max_marks is 99". Each save is a new version, and earlier gradings keep their marks.
- **Reference documents.** Upload your notes or the textbook chapter, as PDF or text. They help the grader
  cite its sources, and they help the duplicate check tell copying from the textbook apart from copying a
  classmate.

## 3. Submissions & Agents
Student uploads are graded automatically in the background, one at a time. This page shows:
- **Counts:** how many are being assessed, need a transcription check, are waiting for your approval, and are finalised or published.
- **A table of every student's latest attempt:** whether it was late, its status, the AI marks, the recommended marks, the final marks, whether it is published, and any duplicate flags.
- **The agent monitor:** every run of the AI pipeline for a submission, step by step, with the model, timing and any error. Use **Retry assessment** if a step failed, for example because the AI service was busy.
- **Upload a paper copy** for a student who has no account.

## 4. Extraction Review
For submissions whose transcription needs a human check, for example because an answer was unreadable,
or writing couldn't be matched to a question:
- The page images are on the left, the transcribed answers on the right.
- Type exactly what the student wrote, keeping their spelling. Use `[[ILLEGIBLE]]` for words nobody can read.
- Press **Save and resume grading.** Your correction is recorded under your name, and grading continues without reading the pages again.

## 5. Teacher Review
For each question you see:
- the answer with the quoted evidence highlighted;
- a table of the AI's level and marks per criterion, whether its quotes were found in the answer (✅),
  the second reviewer's verdict and the recommended marks;
- the reasoning, with the reference passages it cited, and any flags.

**Approving.** The form starts from the recommendation. If you change a mark, you must give a reason;
the reason stays with you and is not shown to the student. Your comment *is* shown to the student.
Press **Approve & Finalise**; you are recorded as the reviewer.

**After approval:** edit the feedback the student will see (one point per line), then press **Publish
result to student**. You can also publish many at once on Results & Publishing.

## 6. Integrity
Pairs of submissions that are identical, or much more alike than either is to your reference material,
shown side by side, with a similarity heatmap per question. Flags never change marks. What to do about
them is your decision.

## 7. Results & Publishing
- **Publish approved results to students:** one button for every approved result that isn't published
  yet. Submissions you haven't approved are never published.
- **Class summary:** average, median, lowest and highest mark, the average per question, the spread of
  marks, late uploads, and who hasn't submitted yet.
- **Export:** CSV, or JSON with the feedback and your override reasons.

## 8. Legacy Evaluator
The original app, unchanged. Its Evaluate button needs the `my_trocr_model/` folder.

---

# For students

## Registering
On the login page, choose **I'm a new student**. Enter your name, e-mail, a password of at least 8
characters, and the **class join code** from your teacher. To join another class later, use **Join
another class** on My Assignments.

## My Assignments
- **Your assignments.** You see the published assignments of your classes, with the instructions,
  the deadline and the questions.
- **Uploading.** Take a clear photo or scan of each page, choose them **in page order**, and press
  **Submit**. JPG, PNG and PDF all work, up to 10 pages. Keep your name off the pages if you can.
- **Uploading again.** You can upload again until the deadline; only your latest upload is marked. After the
  deadline, uploads are refused unless your teacher allows late work, in which case they are marked late.
- **Status.** Each upload shows where it is:

  | Status | Meaning |
  |---|---|
  | Submitted | received |
  | Being assessed | the AI is reading and marking it |
  | With your teacher | your teacher is checking it |
  | Results available | your teacher has published your result |
  | Could not be read | your teacher will check it |

## My Results
Your published results: the total, marks for each question and each part of the rubric, the feedback
your teacher approved, and their comment. **History** lists every published result. Marks appear only
after your teacher has approved **and** published them.

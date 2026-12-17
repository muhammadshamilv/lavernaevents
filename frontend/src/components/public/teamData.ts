// The "Our team" section on the Home page reads everything from here.
//
// To use the real details later, edit this list:
//   - name / role / bio: plain text
//   - photo: put the picture in frontend/public/team/ and write its path,
//     e.g. photo: "/team/priya.jpg" (square photos, at least 400x400, look best).
//     With no photo, a coloured initials badge is shown instead.
//   - links: optional email / phone / linkedin / instagram (leave out what you don't need)
export interface TeamMember {
    name: string;
    role: string;
    bio: string;
    photo?: string;
    links?: {
      email?: string;
      phone?: string;
      linkedin?: string;
      instagram?: string;
    };
  }
  
  // Empty on purpose: the "Our team" section is hidden until real people are
  // added here. Do not add placeholder names.
  export const TEAM: TeamMember[] = [];
